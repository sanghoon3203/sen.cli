//! Phase 2 / L3 Multi-Story 2.5D/3D Building Assembly Engine.
//!
//! Combines multiple views (from one multi-view sheet or multiple `.jww`/`.jwc` files) into a
//! unified Building `(X, Y, Z)` coordinate system anchored at the datum story's `通り芯` origin,
//! linking floors vertically (`吹抜`, `階段`, `floor-ceiling`), decomposing the 3D thermal envelope
//! (`基礎床`, `下屋屋根`, `最上階天井`, `オーバーハング床`, `N/E/S/W 外壁・開口`), and checking
//! Japanese wood-frame structural wall directness (`上下階壁直下率`).

use super::grid::{GridAxis, ModuleGrid};
use super::plan::{plan, Plan};
use super::prim::{dist, union, Flat, Shape, B, P};
use super::section::{extract_ch_notes, section, Section};
use super::view::View;
use super::Model;
use sen_core::json::{Obj, Value};
use std::collections::{BTreeMap, HashMap};

#[derive(Clone, Debug)]
pub struct RegistrationInfo {
    pub offset: [f64; 2],
    /// `"datum" | "grid-labels" | "stair-void-shaft" | "exterior-corner-module"`
    pub method: &'static str,
    pub confidence: f64,
    pub residual_mm: f64,
}

#[derive(Clone, Debug)]
pub struct RegisteredRoom {
    pub ref_id: String,
    pub names: Vec<String>,
    pub zone_kind: &'static str,
    pub area_m2: f64,
    pub label_area_m2: Option<f64>,
    pub bbox: B,
    pub polygon: Vec<P>,
}

#[derive(Clone, Debug)]
pub struct RegisteredWall {
    pub ref_id: String,
    pub a: P,
    pub b: P,
    pub thickness: f64,
    pub exterior: bool,
    pub on_module: bool,
    pub grid_axis: Option<char>,
    pub grid_coord: Option<f64>,
}

#[derive(Clone, Debug)]
pub struct RegisteredOpening {
    pub ref_id: String,
    pub kind: &'static str,
    pub at: P,
    pub width: f64,
    pub exterior: bool,
    pub walls: Vec<usize>,
}

#[derive(Clone, Debug)]
pub struct StoryAssembly {
    pub story_id: String,
    pub story_kind: &'static str,
    pub story_order: i32,
    pub source_file: Option<String>,
    pub view_ref: String,
    pub scale: f64,
    pub elevation_fl_mm: Option<f64>,
    pub story_height_mm: Option<f64>,
    pub ceiling_height_mm: f64,
    pub ch_source: &'static str,
    pub registration: RegistrationInfo,
    pub module_grid: ModuleGrid,
    pub axes_x: Vec<GridAxis>,
    pub axes_y: Vec<GridAxis>,
    pub walls: Vec<RegisteredWall>,
    pub openings: Vec<RegisteredOpening>,
    pub rooms: Vec<RegisteredRoom>,
    pub stair_boxes: Vec<B>,
    pub floor_area_m2: f64,
    pub bbox: B,
}

#[derive(Clone, Debug)]
pub struct VerticalLink {
    /// `"void" | "stair" | "floor-ceiling"`
    pub kind: &'static str,
    pub lower_story: String,
    pub upper_story: String,
    pub overlap_area_m2: f64,
    pub bbox: B,
    pub delta_z_mm: f64,
    pub lower_room_refs: Vec<String>,
    pub upper_room_refs: Vec<String>,
}

#[derive(Clone, Copy, Debug, Default)]
pub struct OrientationWallStats {
    pub length_mm: f64,
    pub gross_area_m2: f64,
    pub opening_area_m2: f64,
    pub net_wall_area_m2: f64,
    pub opening_count: usize,
}

#[derive(Clone, Debug)]
pub struct EnvelopeSummary {
    pub foundation_area_m2: f64,
    pub lower_roof_area_m2: f64,
    pub upper_roof_area_m2: f64,
    pub overhang_floor_area_m2: f64,
    pub total_roof_ceiling_area_m2: f64,
    pub total_conditioned_floor_area_m2: f64,
    pub total_conditioned_volume_m3: f64,
    pub by_orientation: BTreeMap<&'static str, OrientationWallStats>,
}

#[derive(Clone, Debug)]
pub struct StructuralCheck {
    pub lower_story: String,
    pub upper_story: String,
    pub wall_direct_ratio: f64,
    pub exterior_wall_direct_ratio: f64,
    pub supported_wall_length_mm: f64,
    pub total_upper_wall_length_mm: f64,
    pub unsupported_upper_walls: Vec<String>,
}

#[derive(Clone, Debug)]
pub struct BuildingAssembly {
    pub module_kind: &'static str,
    pub module_mm: f64,
    pub half_module_mm: f64,
    pub alignment_basis: &'static str,
    pub stories: Vec<StoryAssembly>,
    pub vertical_links: Vec<VerticalLink>,
    pub envelope: EnvelopeSummary,
    pub structural_check: Option<StructuralCheck>,
}

fn r0(v: f64) -> f64 {
    if v.is_finite() { v.round() } else { 0.0 }
}
fn r2(v: f64) -> f64 {
    if v.is_finite() { (v * 100.0).round() / 100.0 } else { 0.0 }
}
fn r3(v: f64) -> f64 {
    if v.is_finite() { (v * 1000.0).round() / 1000.0 } else { 0.0 }
}

fn point_in_poly(p: P, poly: &[P]) -> bool {
    if poly.len() < 3 {
        return false;
    }
    let mut inside = false;
    let mut j = poly.len() - 1;
    for i in 0..poly.len() {
        let (xi, yi) = (poly[i][0], poly[i][1]);
        let (xj, yj) = (poly[j][0], poly[j][1]);
        if ((yi > p[1]) != (yj > p[1]))
            && (p[0] < (xj - xi) * (p[1] - yi) / ((yj - yi).abs().max(1e-12) * (yj - yi).signum()) + xi)
        {
            inside = !inside;
        }
        j = i;
    }
    inside
}

fn norm_story_tag(s: &str) -> Option<(&'static str, &'static str, i32)> {
    let t: String = s.chars().filter(|c| !c.is_whitespace()).collect();
    let up = t.to_ascii_uppercase();
    if t.contains("基礎") {
        Some(("FND", "foundation", 0))
    } else if t.contains("地下1") || up.contains("B1") {
        Some(("B1", "basement", -1))
    } else if t.contains("1階") || up.contains("1F") {
        Some(("1F", "floor", 1))
    } else if t.contains("2階") || up.contains("2F") {
        Some(("2F", "floor", 2))
    } else if t.contains("3階") || up.contains("3F") {
        Some(("3F", "floor", 3))
    } else if t.contains("小屋裏") || t.contains("ロフト") || up.contains("LOFT") || up.contains("PH") {
        Some(("ATTIC", "attic", 99))
    } else {
        None
    }
}

fn detect_story(flat: &Flat, v: &View, source_file: Option<&str>, has_habitable: bool) -> (&'static str, &'static str, i32, bool) {
    if v.kind == "foundation" && !has_habitable {
        return ("FND", "foundation", 0, true);
    }
    if let Some(title) = &v.title {
        if let Some((id, kind, ord)) = norm_story_tag(title) {
            if !(has_habitable && id == "FND") {
                return (id, kind, ord, true);
            }
        }
    }
    if let Some(fname) = source_file {
        if let Some((id, kind, ord)) = norm_story_tag(fname) {
            if !(has_habitable && id == "FND") {
                return (id, kind, ord, true);
            }
        }
    }
    // Short heading text inside the view
    for &pi in &v.prims {
        if let Shape::Text { text, .. } = &flat.prims[pi].shape {
            if text.chars().count() <= 18 && (text.contains("平面") || text.contains("階") || text.contains('F') || text.contains("小屋裏") || text.contains("ロフト")) {
                if let Some((id, kind, ord)) = norm_story_tag(text) {
                    if !(has_habitable && id == "FND") {
                        return (id, kind, ord, true);
                    }
                }
            }
        }
    }
    ("1F", "floor", 1, false)
}

struct PlanSnapshot<'a> {
    source_file: Option<&'a str>,
    view_idx: usize,
    view: &'a View,
    plan: Plan,
    story_id: String,
    story_kind: &'static str,
    story_order: i32,
    explicit_story: bool,
    has_entry: bool,
    ch_note_mm: Option<f64>,
}

fn snap_to_half(val: f64, phase: f64, half: f64) -> f64 {
    let k = ((val - phase) / half).round();
    phase + k * half
}

fn seg_overlap_len(
    a1: P,
    b1: P,
    a2: P,
    b2: P,
    tol_perp: f64,
) -> f64 {
    let l1 = dist(a1, b1);
    let l2 = dist(a2, b2);
    if l1 < 10.0 || l2 < 10.0 {
        return 0.0;
    }
    let u1 = [(b1[0] - a1[0]) / l1, (b1[1] - a1[1]) / l1];
    let u2 = [(b2[0] - a2[0]) / l2, (b2[1] - a2[1]) / l2];
    if (u1[0] * u2[0] + u1[1] * u2[1]).abs() < 0.985 {
        return 0.0;
    }
    let n2 = [-u2[1], u2[0]];
    let mid1 = [(a1[0] + b1[0]) / 2.0, (a1[1] + b1[1]) / 2.0];
    let perp = ((mid1[0] - a2[0]) * n2[0] + (mid1[1] - a2[1]) * n2[1]).abs();
    if perp > tol_perp {
        return 0.0;
    }
    let t0 = (a1[0] - a2[0]) * u2[0] + (a1[1] - a2[1]) * u2[1];
    let t1 = (b1[0] - a2[0]) * u2[0] + (b1[1] - a2[1]) * u2[1];
    let lo = t0.min(t1).max(0.0);
    let hi = t0.max(t1).min(l2);
    (hi - lo).max(0.0)
}

fn covered_len_on_wall(w: &RegisteredWall, refs: &[&RegisteredWall], tol_perp: f64) -> f64 {
    let l2 = dist(w.a, w.b);
    if l2 < 10.0 {
        return 0.0;
    }
    let u2 = [(w.b[0] - w.a[0]) / l2, (w.b[1] - w.a[1]) / l2];
    let n2 = [-u2[1], u2[0]];
    let mut intervals: Vec<(f64, f64)> = Vec::new();
    for r in refs {
        let l1 = dist(r.a, r.b);
        if l1 < 10.0 {
            continue;
        }
        let u1 = [(r.b[0] - r.a[0]) / l1, (r.b[1] - r.a[1]) / l1];
        if (u1[0] * u2[0] + u1[1] * u2[1]).abs() < 0.985 {
            continue;
        }
        let mid1 = [(r.a[0] + r.b[0]) / 2.0, (r.a[1] + r.b[1]) / 2.0];
        let perp = ((mid1[0] - w.a[0]) * n2[0] + (mid1[1] - w.a[1]) * n2[1]).abs();
        if perp > tol_perp {
            continue;
        }
        let t0 = (r.a[0] - w.a[0]) * u2[0] + (r.a[1] - w.a[1]) * u2[1];
        let t1 = (r.b[0] - w.a[0]) * u2[0] + (r.b[1] - w.a[1]) * u2[1];
        let lo = t0.min(t1).max(0.0);
        let hi = t0.max(t1).min(l2);
        if hi > lo + 1.0 {
            intervals.push((lo, hi));
        }
    }
    if intervals.is_empty() {
        return 0.0;
    }
    intervals.sort_by(|a, b| a.0.total_cmp(&b.0));
    let mut merged = Vec::new();
    let mut cur = intervals[0];
    for &(s, e) in &intervals[1..] {
        if s <= cur.1 + 10.0 {
            cur.1 = cur.1.max(e);
        } else {
            merged.push(cur);
            cur = (s, e);
        }
    }
    merged.push(cur);
    merged.into_iter().map(|(s, e)| e - s).sum()
}

fn shift_box(b: B, dx: f64, dy: f64) -> B {
    [b[0] + dx, b[1] + dy, b[2] + dx, b[3] + dy]
}

fn is_opening_tag_label(lbl: &str) -> bool {
    let prefixes = ["AW", "SD", "GD", "PD", "EW", "FD", "W", "D"];
    for p in prefixes {
        if let Some(rest) = lbl.strip_prefix(p) {
            if !rest.is_empty() && rest.chars().all(|c| c.is_ascii_digit()) {
                return true;
            }
        }
    }
    false
}

/// Find the largest 1D consensus cluster of alignment offsets (within `tol_mm`),
/// returning `(mean_offset, max_abs_residual, inlier_count)`.
fn consensus_offset(vals: &[f64], tol_mm: f64) -> Option<(f64, f64, usize)> {
    if vals.is_empty() {
        return None;
    }
    let mut best: Option<(usize, f64, f64, f64)> = None; // (count, neg_spread, mean, max_res)
    for &anchor in vals {
        let cluster: Vec<f64> = vals.iter().copied().filter(|&v| (v - anchor).abs() <= tol_mm).collect();
        let cnt = cluster.len();
        let lo = cluster.iter().copied().fold(f64::INFINITY, f64::min);
        let hi = cluster.iter().copied().fold(f64::NEG_INFINITY, f64::max);
        let spread = hi - lo;
        let mean = cluster.iter().sum::<f64>() / cnt as f64;
        let max_res = cluster.iter().map(|v| (v - mean).abs()).fold(0.0f64, f64::max);
        let better = match best {
            None => true,
            Some((bc, b_neg_sp, _, _)) => cnt > bc || (cnt == bc && -spread > b_neg_sp),
        };
        if better {
            best = Some((cnt, -spread, mean, max_res));
        }
    }
    best.map(|(cnt, _, mean, max_res)| (mean, max_res, cnt))
}

fn indoor_rooms_bbox_reg(rooms: &[RegisteredRoom]) -> Option<B> {
    let mut b: Option<B> = None;
    for r in rooms {
        if r.zone_kind == "exterior" {
            continue;
        }
        b = Some(match b {
            Some(cur) => union(cur, r.bbox),
            None => r.bbox,
        });
    }
    b
}

fn wall_near_box(a: P, b: P, bx: B, pad: f64) -> bool {
    let min_x = a[0].min(b[0]);
    let max_x = a[0].max(b[0]);
    let min_y = a[1].min(b[1]);
    let max_y = a[1].max(b[1]);
    max_x >= bx[0] - pad && min_x <= bx[2] + pad && max_y >= bx[1] - pad && min_y <= bx[3] + pad
}

/// Collapse duplicate parallel/collinear exterior wall segments on the same facade line
/// (within `perp_tol_mm` transversely and `gap_tol_mm` axially) without merging real setbacks.
fn merge_collinear_wall_lengths(segs: &[(f64, f64, f64)], perp_tol_mm: f64, gap_tol_mm: f64) -> f64 {
    if segs.is_empty() {
        return 0.0;
    }
    let mut sorted = segs.to_vec();
    sorted.sort_by(|a, b| a.0.total_cmp(&b.0).then(a.1.total_cmp(&b.1)));
    let mut clusters: Vec<(f64, Vec<(f64, f64)>)> = Vec::new();
    for (perp, t0, t1) in sorted {
        let (lo, hi) = (t0.min(t1), t0.max(t1));
        if hi - lo < 10.0 {
            continue;
        }
        if let Some(last) = clusters.last_mut().filter(|(anchor, _)| (perp - *anchor).abs() <= perp_tol_mm) {
            last.1.push((lo, hi));
        } else {
            clusters.push((perp, vec![(lo, hi)]));
        }
    }
    let mut total = 0.0;
    for (_, mut ivals) in clusters {
        ivals.sort_by(|a, b| a.0.total_cmp(&b.0));
        let mut cur = ivals[0];
        for &(s, e) in &ivals[1..] {
            if s <= cur.1 + gap_tol_mm {
                cur.1 = cur.1.max(e);
            } else {
                total += cur.1 - cur.0;
                cur = (s, e);
            }
        }
        total += cur.1 - cur.0;
    }
    total
}

fn box_iou(a: B, b: B) -> f64 {
    let iw = (a[2].min(b[2]) - a[0].max(b[0])).max(0.0);
    let ih = (a[3].min(b[3]) - a[1].max(b[1])).max(0.0);
    let inter = iw * ih;
    if inter <= 0.0 {
        return 0.0;
    }
    let aa = (a[2] - a[0]).max(0.0) * (a[3] - a[1]).max(0.0);
    let ba = (b[2] - b[0]).max(0.0) * (b[3] - b[1]).max(0.0);
    let denom = (aa + ba - inter).max(1e-9);
    inter / denom
}

/// Assemble all models (single multi-view file or main + `--extra` files) into a unified 2.5D/3D BuildingAssembly.
pub fn assemble_models(inputs: &[(Option<&str>, &Model)]) -> Option<BuildingAssembly> {
    let mut snaps: Vec<PlanSnapshot<'_>> = Vec::new();
    let mut sections: Vec<Section> = Vec::new();

    for (src_file, model) in inputs {
        for (vi, v) in model.views.iter().enumerate() {
            if v.scale <= 1.0 || v.prims.len() < 8 {
                continue;
            }
            match v.kind {
                "plan" | "foundation" => {
                    let pl = plan(&model.flat, v, &model.roles[vi]);
                    if pl.rooms.is_empty() && (!v.on_paper || pl.walls.len() < 4) {
                        continue;
                    }
                    let has_habitable = pl.rooms.iter().any(|r| r.zone_kind == "habitable");
                    let (sid, skind, sord, explicit_story) = detect_story(&model.flat, v, *src_file, has_habitable);
                    let has_entry = v.prims.iter().any(|&i| {
                        matches!(&model.flat.prims[i].shape, Shape::Text { text, .. } if text.contains("玄関") || text.contains("ポーチ"))
                    });
                    let ch_note_mm = extract_ch_notes(&model.flat, &v.prims)
                        .first()
                        .map(|n| n.ch_mm);
                    snaps.push(PlanSnapshot {
                        source_file: *src_file,
                        view_idx: vi,
                        view: v,
                        plan: pl,
                        story_id: sid.to_owned(),
                        story_kind: skind,
                        story_order: sord,
                        explicit_story,
                        has_entry,
                        ch_note_mm,
                    });
                }
                "section" | "elevation" | "detail" | "interior-elevation" => {
                    sections.push(section(&model.flat, v));
                }
                _ => {}
            }
        }
    }

    // If a source file has any plan view with recognized rooms, drop empty 0-room fragment views from that file
    let files_with_rooms: std::collections::HashSet<Option<&str>> = snaps
        .iter()
        .filter(|s| !s.plan.rooms.is_empty())
        .map(|s| s.source_file)
        .collect();
    if !files_with_rooms.is_empty() {
        snaps.retain(|s| !s.plan.rooms.is_empty() || !files_with_rooms.contains(&s.source_file));
    }

    if snaps.is_empty() {
        return None;
    }

    // Disambiguate untitled floor views if needed without colliding with explicit story labels
    let floor_count = snaps.iter().filter(|s| s.story_kind == "floor").count();
    if floor_count > 1 && snaps.iter().any(|s| s.story_kind == "floor" && !s.explicit_story) {
        let mut used_orders: std::collections::HashSet<i32> = snaps
            .iter()
            .filter(|s| s.story_kind == "floor" && s.explicit_story)
            .map(|s| s.story_order)
            .collect();
        if !used_orders.contains(&1) {
            if let Some(entry_pos) = snaps.iter().position(|s| s.story_kind == "floor" && !s.explicit_story && s.has_entry) {
                snaps[entry_pos].story_id = "1F".to_owned();
                snaps[entry_pos].story_order = 1;
                snaps[entry_pos].explicit_story = true;
                used_orders.insert(1);
            }
        }
        let mut next_ord = 1i32;
        for s in &mut snaps {
            if s.story_kind == "floor" && !s.explicit_story {
                while used_orders.contains(&next_ord) && next_ord < 3 {
                    next_ord += 1;
                }
                let ord = next_ord.min(3);
                used_orders.insert(ord);
                s.story_order = ord;
                s.story_id = format!("{ord}F");
                next_ord += 1;
            }
        }
    }

    // Deduplicate same `(source_file, story_id)` (e.g., an on-paper 1F plan + an off-paper revision copy)
    let mut best_by_key: HashMap<(Option<String>, String), usize> = HashMap::new();
    let score_snap = |s: &PlanSnapshot<'_>| -> (usize, usize, usize) {
        (usize::from(s.view.on_paper), s.plan.rooms.len(), s.plan.walls.len())
    };
    for (i, s) in snaps.iter().enumerate() {
        let key = (s.source_file.map(str::to_owned), s.story_id.clone());
        match best_by_key.get(&key).copied() {
            None => { best_by_key.insert(key, i); }
            Some(prev) if score_snap(s) > score_snap(&snaps[prev]) => { best_by_key.insert(key, i); }
            _ => {}
        }
    }
    let keep_indices: std::collections::HashSet<usize> = best_by_key.into_values().collect();
    let mut idx_cur = 0usize;
    snaps.retain(|_| {
        let keep = keep_indices.contains(&idx_cur);
        idx_cur += 1;
        keep
    });

    // Aggregate Z levels & section CH notes
    let mut fl_by_story: HashMap<String, f64> = HashMap::new();
    let mut sec_ch_all: Vec<(Option<String>, f64)> = Vec::new();
    for sec in &sections {
        for lvl in &sec.levels {
            let z = lvl.stated.or(lvl.measured);
            if let Some(zv) = z {
                match lvl.name.as_str() {
                    "1FL" => { fl_by_story.entry("1F".to_owned()).or_insert(zv); }
                    "2FL" => { fl_by_story.entry("2F".to_owned()).or_insert(zv); }
                    "3FL" => { fl_by_story.entry("3F".to_owned()).or_insert(zv); }
                    "基礎天端" => { fl_by_story.entry("FND".to_owned()).or_insert(zv); }
                    _ => {}
                }
            }
        }
        for cn in &sec.ceiling_heights {
            sec_ch_all.push((cn.story.clone(), cn.ch_mm));
        }
    }

    // Sort stories by structural order (FND, B1, 1F, 2F, 3F, ATTIC)
    snaps.sort_by_key(|s| (s.story_order, s.view_idx));

    let z_1f = *fl_by_story.get("1F").unwrap_or(&500.0);
    let z_2f = *fl_by_story.get("2F").unwrap_or(&(z_1f + 2850.0));
    let z_3f = *fl_by_story.get("3F").unwrap_or(&(z_2f + 2800.0));
    let z_attic = snaps
        .iter()
        .filter(|s| s.story_kind == "floor")
        .map(|s| s.story_order)
        .max()
        .map(|max_f| match max_f {
            1 => z_1f + 2600.0,
            2 => z_2f + 2600.0,
            _ => z_3f + 2600.0,
        })
        .unwrap_or(z_2f + 2600.0);

    // Choose datum story: prefer 1F, else lowest positive floor, else first snap
    let datum_idx = snaps
        .iter()
        .position(|s| s.story_id == "1F")
        .or_else(|| snaps.iter().position(|s| s.story_kind == "floor"))
        .unwrap_or(0);

    let datum_mg = &snaps[datum_idx].plan.module_grid;
    let datum_offset = [-datum_mg.origin[0], -datum_mg.origin[1]];

    let norm_lbl = |s: &str| -> String { s.trim().to_ascii_uppercase() };

    let datum_axes_x: Vec<(String, f64)> = datum_mg
        .axes_x
        .iter()
        .filter(|a| a.source == "explicit")
        .map(|a| (norm_lbl(&a.label), a.pos + datum_offset[0]))
        .collect();
    let datum_axes_y: Vec<(String, f64)> = datum_mg
        .axes_y
        .iter()
        .filter(|a| a.source == "explicit")
        .map(|a| (norm_lbl(&a.label), a.pos + datum_offset[1]))
        .collect();

    let datum_rbox = super::prim::bbox(
        snaps[datum_idx]
            .plan
            .rooms
            .iter()
            .filter(|r| r.zone_kind != "exterior")
            .flat_map(|r| [[r.bbox[0], r.bbox[1]], [r.bbox[2], r.bbox[3]]]),
    );
    let datum_walls_shifted: Vec<(P, P, bool)> = snaps[datum_idx]
        .plan
        .walls
        .iter()
        .filter(|w| datum_rbox.is_none_or(|rb| wall_near_box(w.a, w.b, rb, 1200.0)))
        .map(|w| {
            (
                [w.a[0] + datum_offset[0], w.a[1] + datum_offset[1]],
                [w.b[0] + datum_offset[0], w.b[1] + datum_offset[1]],
                w.exterior == Some(true),
            )
        })
        .collect();

    let stair_boxes_of = |pl: &Plan| -> Vec<B> {
        let mut bs: Vec<B> = pl.stairs.iter().map(|st| st.bbox).collect();
        for r in &pl.rooms {
            if r.zone_kind == "stair" {
                bs.push(r.bbox);
            }
        }
        bs
    };
    let datum_stairs: Vec<B> = stair_boxes_of(&snaps[datum_idx].plan)
        .into_iter()
        .map(|b| shift_box(b, datum_offset[0], datum_offset[1]))
        .collect();
    let datum_wbox = super::prim::bbox(
        datum_walls_shifted.iter().flat_map(|(a, b, _)| [*a, *b]),
    )
    .unwrap_or_else(|| shift_box(snaps[datum_idx].view.bbox, datum_offset[0], datum_offset[1]));

    let mut stories = Vec::with_capacity(snaps.len());
    for (idx, sn) in snaps.iter().enumerate() {
        let reg = if idx == datum_idx {
            RegistrationInfo {
                offset: datum_offset,
                method: "datum",
                confidence: 1.0,
                residual_mm: 0.0,
            }
        } else {
            // Tier 1: matching explicit 通り芯 labels on X and Y (with outlier rejection)
            let cur_x: Vec<(String, f64)> = sn
                .plan
                .module_grid
                .axes_x
                .iter()
                .filter(|a| a.source == "explicit")
                .map(|a| (norm_lbl(&a.label), a.pos))
                .filter(|(l, _)| !is_opening_tag_label(l))
                .collect();
            let cur_y: Vec<(String, f64)> = sn
                .plan
                .module_grid
                .axes_y
                .iter()
                .filter(|a| a.source == "explicit")
                .map(|a| (norm_lbl(&a.label), a.pos))
                .filter(|(l, _)| !is_opening_tag_label(l))
                .collect();

            let mut dx_matches: Vec<f64> = Vec::new();
            for (lbl, dpos) in &datum_axes_x {
                if is_opening_tag_label(lbl) {
                    continue;
                }
                if let Some((_, cpos)) = cur_x.iter().find(|(cl, _)| cl == lbl) {
                    dx_matches.push(dpos - cpos);
                }
            }
            let mut dy_matches: Vec<f64> = Vec::new();
            for (lbl, dpos) in &datum_axes_y {
                if is_opening_tag_label(lbl) {
                    continue;
                }
                if let Some((_, cpos)) = cur_y.iter().find(|(cl, _)| cl == lbl) {
                    dy_matches.push(dpos - cpos);
                }
            }

            let grid_consensus = match (
                consensus_offset(&dx_matches, 80.0),
                consensus_offset(&dy_matches, 80.0),
            ) {
                (Some((dx, res_x, in_x)), Some((dy, res_y, in_y))) => {
                    let res = res_x.hypot(res_y);
                    let min_in_x = if dx_matches.len() >= 3 { 2 } else { 1 };
                    let min_in_y = if dy_matches.len() >= 3 { 2 } else { 1 };
                    let non_conflicting =
                        (in_x >= min_in_x && in_y >= min_in_y)
                        && (in_x + in_y >= 3 || (dx_matches.len() == 1 && dy_matches.len() == 1));
                    if non_conflicting && res <= 250.0 {
                        Some((dx, dy, r2(res)))
                    } else {
                        None
                    }
                }
                _ => None,
            };

            if let Some((dx, dy, residual_mm)) = grid_consensus {
                RegistrationInfo {
                    offset: [dx, dy],
                    method: "grid-labels",
                    confidence: 0.98,
                    residual_mm,
                }
            } else {
                // Tier 2: stairwell / void shaft anchor snapped to half-module
                let cur_stairs = stair_boxes_of(&sn.plan);
                let half = datum_mg.half_module_mm;
                let base_dx = -sn.plan.module_grid.origin[0];
                let base_dy = -sn.plan.module_grid.origin[1];

                if !datum_stairs.is_empty() && !cur_stairs.is_empty() {
                    let ds = datum_stairs[0];
                    let cs = cur_stairs[0];
                    let raw_dx = (ds[0] + ds[2]) / 2.0 - (cs[0] + cs[2]) / 2.0;
                    let raw_dy = (ds[1] + ds[3]) / 2.0 - (cs[1] + cs[3]) / 2.0;
                    let dx = snap_to_half(raw_dx, base_dx, half);
                    let dy = snap_to_half(raw_dy, base_dy, half);
                    RegistrationInfo {
                        offset: [dx, dy],
                        method: "stair-void-shaft",
                        confidence: 0.88,
                        residual_mm: r2((raw_dx - dx).hypot(raw_dy - dy)),
                    }
                } else {
                    // Tier 3: corner-pair scoring against exterior + interior walls snapped to half-module
                    let cur_rbox = super::prim::bbox(
                        sn.plan
                            .rooms
                            .iter()
                            .filter(|r| r.zone_kind != "exterior")
                            .flat_map(|r| [[r.bbox[0], r.bbox[1]], [r.bbox[2], r.bbox[3]]]),
                    );
                    let cur_walls_near: Vec<_> = sn
                        .plan
                        .walls
                        .iter()
                        .filter(|w| cur_rbox.is_none_or(|rb| wall_near_box(w.a, w.b, rb, 1200.0)))
                        .collect();
                    let cur_wbox = super::prim::bbox(cur_walls_near.iter().flat_map(|w| [w.a, w.b]))
                        .unwrap_or(sn.view.bbox);
                    let d_corners = [
                        [datum_wbox[0], datum_wbox[1]],
                        [datum_wbox[2], datum_wbox[1]],
                        [datum_wbox[0], datum_wbox[3]],
                        [datum_wbox[2], datum_wbox[3]],
                    ];
                    let c_corners = [
                        [cur_wbox[0], cur_wbox[1]],
                        [cur_wbox[2], cur_wbox[1]],
                        [cur_wbox[0], cur_wbox[3]],
                        [cur_wbox[2], cur_wbox[3]],
                    ];
                    let mut best = (f64::NEG_INFINITY, [base_dx, base_dy]);
                    for &dc in &d_corners {
                        for &cc in &c_corners {
                            let dx = snap_to_half(dc[0] - cc[0], base_dx, half);
                            let dy = snap_to_half(dc[1] - cc[1], base_dy, half);
                            let mut score = 0.0;
                            for w in &sn.plan.walls {
                                let wa = [w.a[0] + dx, w.a[1] + dy];
                                let wb = [w.b[0] + dx, w.b[1] + dy];
                                let w_ext = w.exterior == Some(true);
                                for (da, db, d_ext) in &datum_walls_shifted {
                                    let ov = seg_overlap_len(wa, wb, *da, *db, 65.0);
                                    if ov > 0.0 {
                                        let mult = if w_ext && *d_ext { 2.0 } else { 1.0 };
                                        score += ov * mult;
                                    }
                                }
                            }
                            for ds in &datum_stairs {
                                for cs in &cur_stairs {
                                    score += 3000.0 * box_iou(*ds, shift_box(*cs, dx, dy));
                                }
                            }
                            if score > best.0 {
                                best = (score, [dx, dy]);
                            }
                        }
                    }
                    RegistrationInfo {
                        offset: best.1,
                        method: "exterior-corner-module",
                        confidence: 0.72,
                        residual_mm: 0.0,
                    }
                }
            }
        };

        let [dx, dy] = reg.offset;
        let elev = match sn.story_id.as_str() {
            "FND" => fl_by_story.get("FND").copied().or(Some(0.0)),
            "B1" => Some(z_1f - 2800.0),
            "1F" => Some(z_1f),
            "2F" => Some(z_2f),
            "3F" => Some(z_3f),
            "ATTIC" => Some(z_attic),
            _ => None,
        };
        let story_height_mm = match sn.story_id.as_str() {
            "1F" => Some((z_2f - z_1f).max(2200.0)),
            "2F" => Some((z_3f - z_2f).max(2200.0)),
            "3F" | "ATTIC" => Some(2600.0),
            _ => None,
        };
        let (ceiling_height_mm, ch_source) = if let Some(ch) = sn.ch_note_mm {
            (ch, "plan-text")
        } else if let Some((_, ch)) = sec_ch_all
            .iter()
            .find(|(st, _)| st.as_deref() == Some(sn.story_id.as_str()))
        {
            (*ch, "section")
        } else if let Some((_, ch)) = sec_ch_all.iter().find(|(st, _)| st.is_none()) {
            (*ch, "section")
        } else {
            (2400.0, "default-wood-2400")
        };

        let shift_axis = |ax: &GridAxis| GridAxis {
            axis: ax.axis,
            pos: ax.pos + if ax.axis == 'X' { dx } else { dy },
            label: ax.label.clone(),
            source: ax.source,
            a: [ax.a[0] + dx, ax.a[1] + dy],
            b: [ax.b[0] + dx, ax.b[1] + dy],
            prim: ax.prim,
        };

        let axes_x: Vec<GridAxis> = sn.plan.module_grid.axes_x.iter().map(shift_axis).collect();
        let axes_y: Vec<GridAxis> = sn.plan.module_grid.axes_y.iter().map(shift_axis).collect();

        let walls: Vec<RegisteredWall> = sn
            .plan
            .walls
            .iter()
            .enumerate()
            .map(|(i, w)| RegisteredWall {
                ref_id: format!("{}:wall:{}", sn.story_id, i + 1),
                a: [w.a[0] + dx, w.a[1] + dy],
                b: [w.b[0] + dx, w.b[1] + dy],
                thickness: w.thickness,
                exterior: w.exterior == Some(true),
                on_module: w.on_module,
                grid_axis: w.grid_axis,
                grid_coord: w.grid_coord,
            })
            .collect();

        let openings: Vec<RegisteredOpening> = sn
            .plan
            .openings
            .iter()
            .enumerate()
            .map(|(i, o)| RegisteredOpening {
                ref_id: format!("{}:opening:{}", sn.story_id, i + 1),
                kind: o.kind,
                at: [o.at[0] + dx, o.at[1] + dy],
                width: o.width,
                exterior: o.exterior,
                walls: o.walls.clone(),
            })
            .collect();

        let rooms: Vec<RegisteredRoom> = sn
            .plan
            .rooms
            .iter()
            .enumerate()
            .map(|(i, r)| {
                let poly: Vec<P> = r.polygon.iter().map(|q| [q[0] + dx, q[1] + dy]).collect();
                let bbox = shift_box(r.bbox, dx, dy);
                RegisteredRoom {
                    ref_id: format!("{}:room:{}", sn.story_id, i + 1),
                    names: r.names.clone(),
                    zone_kind: r.zone_kind,
                    area_m2: r.area,
                    label_area_m2: r.label_area,
                    bbox,
                    polygon: poly,
                }
            })
            .collect();

        let stair_boxes: Vec<B> = sn
            .plan
            .stairs
            .iter()
            .map(|st| shift_box(st.bbox, dx, dy))
            .chain(
                rooms
                    .iter()
                    .filter(|r| r.zone_kind == "stair")
                    .map(|r| r.bbox),
            )
            .collect();

        let floor_area_m2 = r2(rooms
            .iter()
            .filter(|r| r.zone_kind != "void" && r.zone_kind != "exterior")
            .map(|r| r.area_m2)
            .sum());

        let rbox = indoor_rooms_bbox_reg(&rooms);
        let bbox = match rbox {
            Some(rb) => super::prim::bbox(
                walls
                    .iter()
                    .filter(|w| wall_near_box(w.a, w.b, rb, 1200.0))
                    .flat_map(|w| [w.a, w.b])
                    .chain([[rb[0], rb[1]], [rb[2], rb[3]]]),
            )
            .unwrap_or(rb),
            None => super::prim::bbox(walls.iter().flat_map(|w| [w.a, w.b]))
                .unwrap_or_else(|| shift_box(sn.view.bbox, dx, dy)),
        };

        stories.push(StoryAssembly {
            story_id: sn.story_id.clone(),
            story_kind: sn.story_kind,
            story_order: sn.story_order,
            source_file: sn.source_file.map(str::to_owned),
            view_ref: format!("view:{}", sn.view_idx + 1),
            scale: sn.view.scale,
            elevation_fl_mm: elev,
            story_height_mm,
            ceiling_height_mm,
            ch_source,
            registration: reg,
            module_grid: sn.plan.module_grid.clone(),
            axes_x,
            axes_y,
            walls,
            openings,
            rooms,
            stair_boxes,
            floor_area_m2,
            bbox,
        });
    }

    // Build unified raster across floor stories for 3D vertical links and thermal envelope
    let floor_indices: Vec<usize> = stories
        .iter()
        .enumerate()
        .filter(|(_, s)| s.story_kind == "floor" || s.story_kind == "attic")
        .map(|(i, _)| i)
        .collect();

    let mut global_box = stories[0].bbox;
    for s in &stories[1..] {
        global_box = union(global_box, s.bbox);
    }
    let cell = (datum_mg.half_module_mm / 4.0).clamp(100.0, 150.0);
    let gx0 = global_box[0] - cell;
    let gy0 = global_box[1] - cell;
    let gw = (((global_box[2] - gx0) / cell).ceil() as usize + 2).min(600);
    let gh = (((global_box[3] - gy0) / cell).ceil() as usize + 2).min(600);
    let cell_area_m2 = (cell * cell) / 1.0e6;

    // Mask per floor_indices item: 0=outside, 1=conditioned, 2=stair, 3=void, 4=exterior
    #[derive(Clone, Copy, PartialEq, Eq)]
    enum CellKind {
        Outside,
        Conditioned,
        Stair,
        Void,
        Exterior,
    }
    struct StoryMask {
        story_idx: usize,
        cells: Vec<(CellKind, Option<usize>)>,
    }

    let mut masks: Vec<StoryMask> = Vec::with_capacity(floor_indices.len());
    for &si in &floor_indices {
        let st = &stories[si];
        let mut cells = vec![(CellKind::Outside, None); gw * gh];
        for (ri, r) in st.rooms.iter().enumerate() {
            let ck = match r.zone_kind {
                "void" => CellKind::Void,
                "stair" => CellKind::Stair,
                "exterior" => CellKind::Exterior,
                _ => CellKind::Conditioned,
            };
            let xa = (((r.bbox[0] - gx0) / cell).floor().max(0.0) as usize).min(gw.saturating_sub(1));
            let xb = (((r.bbox[2] - gx0) / cell).ceil().max(0.0) as usize).min(gw.saturating_sub(1));
            let ya = (((r.bbox[1] - gy0) / cell).floor().max(0.0) as usize).min(gh.saturating_sub(1));
            let yb = (((r.bbox[3] - gy0) / cell).ceil().max(0.0) as usize).min(gh.saturating_sub(1));
            for y in ya..=yb {
                for x in xa..=xb {
                    let pt = [gx0 + (x as f64 + 0.5) * cell, gy0 + (y as f64 + 0.5) * cell];
                    let inside = if r.polygon.len() >= 3 {
                        point_in_poly(pt, &r.polygon)
                    } else {
                        true
                    };
                    if inside {
                        cells[y * gw + x] = (ck, Some(ri));
                    }
                }
            }
        }
        // Mark stair bounding boxes (if not already tagged void/stair)
        for &sb in &st.stair_boxes {
            let xa = (((sb[0] - gx0) / cell).floor().max(0.0) as usize).min(gw.saturating_sub(1));
            let xb = (((sb[2] - gx0) / cell).ceil().max(0.0) as usize).min(gw.saturating_sub(1));
            let ya = (((sb[1] - gy0) / cell).floor().max(0.0) as usize).min(gh.saturating_sub(1));
            let yb = (((sb[3] - gy0) / cell).ceil().max(0.0) as usize).min(gh.saturating_sub(1));
            for y in ya..=yb {
                for x in xa..=xb {
                    let c = &mut cells[y * gw + x];
                    if matches!(c.0, CellKind::Outside | CellKind::Conditioned) {
                        c.0 = CellKind::Stair;
                    }
                }
            }
        }
        masks.push(StoryMask { story_idx: si, cells });
    }

    // Vertical links between consecutive floor stories
    let mut vertical_links: Vec<VerticalLink> = Vec::new();
    for pair in masks.windows(2) {
        let low_m = &pair[0];
        let high_m = &pair[1];
        let low_s = &stories[low_m.story_idx];
        let high_s = &stories[high_m.story_idx];
        let dz = high_s.elevation_fl_mm.unwrap_or(z_2f) - low_s.elevation_fl_mm.unwrap_or(z_1f);

        let mut void_cnt = 0usize;
        let mut stair_cnt = 0usize;
        let mut slab_cnt = 0usize;
        let mut void_box: Option<B> = None;
        let mut stair_box: Option<B> = None;
        let mut slab_box: Option<B> = None;
        let mut void_low_refs = Vec::new();
        let mut void_high_refs = Vec::new();
        let mut stair_low_refs = Vec::new();
        let mut stair_high_refs = Vec::new();
        let mut slab_low_refs = Vec::new();
        let mut slab_high_refs = Vec::new();

        let upd = |b: &mut Option<B>, x: usize, y: usize| {
            let cb = [gx0 + x as f64 * cell, gy0 + y as f64 * cell, gx0 + (x + 1) as f64 * cell, gy0 + (y + 1) as f64 * cell];
            *b = Some(match *b { Some(cur) => union(cur, cb), None => cb });
        };

        for y in 0..gh {
            for x in 0..gw {
                let idx = y * gw + x;
                let (lc, lr) = low_m.cells[idx];
                let (hc, hr) = high_m.cells[idx];
                let l_cond = matches!(lc, CellKind::Conditioned | CellKind::Stair);
                if hc == CellKind::Void && l_cond {
                    void_cnt += 1;
                    upd(&mut void_box, x, y);
                    if let Some(ri) = lr {
                        let rref = low_s.rooms[ri].ref_id.clone();
                        if !void_low_refs.contains(&rref) { void_low_refs.push(rref); }
                    }
                    if let Some(ri) = hr {
                        let rref = high_s.rooms[ri].ref_id.clone();
                        if !void_high_refs.contains(&rref) { void_high_refs.push(rref); }
                    }
                } else if lc == CellKind::Stair && hc == CellKind::Stair {
                    stair_cnt += 1;
                    upd(&mut stair_box, x, y);
                    if let Some(ri) = lr {
                        let rref = low_s.rooms[ri].ref_id.clone();
                        if !stair_low_refs.contains(&rref) { stair_low_refs.push(rref); }
                    }
                    if let Some(ri) = hr {
                        let rref = high_s.rooms[ri].ref_id.clone();
                        if !stair_high_refs.contains(&rref) { stair_high_refs.push(rref); }
                    }
                } else if lc == CellKind::Conditioned && hc == CellKind::Conditioned {
                    slab_cnt += 1;
                    upd(&mut slab_box, x, y);
                    if let Some(ri) = lr {
                        let rref = low_s.rooms[ri].ref_id.clone();
                        if !slab_low_refs.contains(&rref) { slab_low_refs.push(rref); }
                    }
                    if let Some(ri) = hr {
                        let rref = high_s.rooms[ri].ref_id.clone();
                        if !slab_high_refs.contains(&rref) { slab_high_refs.push(rref); }
                    }
                }
            }
        }

        if void_cnt as f64 * cell_area_m2 >= 0.3 {
            vertical_links.push(VerticalLink {
                kind: "void",
                lower_story: low_s.story_id.clone(),
                upper_story: high_s.story_id.clone(),
                overlap_area_m2: r2(void_cnt as f64 * cell_area_m2),
                bbox: void_box.unwrap_or([0.0; 4]),
                delta_z_mm: r0(dz),
                lower_room_refs: void_low_refs,
                upper_room_refs: void_high_refs,
            });
        }
        if stair_cnt as f64 * cell_area_m2 >= 0.3 {
            vertical_links.push(VerticalLink {
                kind: "stair",
                lower_story: low_s.story_id.clone(),
                upper_story: high_s.story_id.clone(),
                overlap_area_m2: r2(stair_cnt as f64 * cell_area_m2),
                bbox: stair_box.unwrap_or([0.0; 4]),
                delta_z_mm: r0(dz),
                lower_room_refs: stair_low_refs,
                upper_room_refs: stair_high_refs,
            });
        }
        if slab_cnt as f64 * cell_area_m2 >= 0.3 {
            vertical_links.push(VerticalLink {
                kind: "floor-ceiling",
                lower_story: low_s.story_id.clone(),
                upper_story: high_s.story_id.clone(),
                overlap_area_m2: r2(slab_cnt as f64 * cell_area_m2),
                bbox: slab_box.unwrap_or([0.0; 4]),
                delta_z_mm: r0(dz),
                lower_room_refs: slab_low_refs,
                upper_room_refs: slab_high_refs,
            });
        }
    }

    // 3D Thermal Envelope Decomposition
    let is_indoor = |ck: CellKind| matches!(ck, CellKind::Conditioned | CellKind::Stair);
    let is_enclosed = |ck: CellKind| matches!(ck, CellKind::Conditioned | CellKind::Stair | CellKind::Void);

    let foundation_area_m2 = masks
        .first()
        .map(|m| m.cells.iter().filter(|(ck, _)| is_indoor(*ck)).count() as f64 * cell_area_m2)
        .unwrap_or(0.0);

    let mut lower_roof_m2 = 0.0;
    for k in 0..masks.len().saturating_sub(1) {
        let low = &masks[k];
        let high = &masks[k + 1];
        let cnt = low
            .cells
            .iter()
            .zip(&high.cells)
            .filter(|((lc, _), (hc, _))| is_indoor(*lc) && !is_enclosed(*hc))
            .count();
        lower_roof_m2 += cnt as f64 * cell_area_m2;
    }

    let upper_roof_m2 = masks
        .last()
        .map(|m| m.cells.iter().filter(|(ck, _)| is_enclosed(*ck)).count() as f64 * cell_area_m2)
        .unwrap_or(0.0);

    let mut overhang_floor_m2 = 0.0;
    for k in 1..masks.len() {
        let low = &masks[k - 1];
        let high = &masks[k];
        let cnt = high
            .cells
            .iter()
            .zip(&low.cells)
            .filter(|((hc, _), (lc, _))| is_indoor(*hc) && !is_indoor(*lc))
            .count();
        overhang_floor_m2 += cnt as f64 * cell_area_m2;
    }

    let total_conditioned_floor_area_m2: f64 = floor_indices.iter().map(|&si| stories[si].floor_area_m2).sum();
    let total_conditioned_volume_m3: f64 = floor_indices
        .iter()
        .flat_map(|&si| {
            let ch_m = stories[si].ceiling_height_mm / 1000.0;
            stories[si]
                .rooms
                .iter()
                .filter(|r| r.zone_kind != "exterior")
                .map(move |r| r.area_m2 * ch_m)
        })
        .sum();

    // Exterior walls & openings by cardinal orientation N / E / S / W
    let mut by_orientation: BTreeMap<&'static str, OrientationWallStats> = BTreeMap::new();
    for dir in ["N", "E", "S", "W"] {
        by_orientation.insert(dir, OrientationWallStats::default());
    }
    for &si in &floor_indices {
        let st = &stories[si];
        let ch_m = st.ceiling_height_mm / 1000.0;
        let sb = st.bbox;
        let scx = (sb[0] + sb[2]) / 2.0;
        let scy = (sb[1] + sb[3]) / 2.0;
        let rbox = indoor_rooms_bbox_reg(&st.rooms);
        let mut wall_dir: Vec<&'static str> = vec!["N"; st.walls.len()];
        let mut segs_by_ori: BTreeMap<&'static str, Vec<(f64, f64, f64)>> = BTreeMap::new();
        for dir in ["N", "E", "S", "W"] {
            segs_by_ori.insert(dir, Vec::new());
        }

        for (wi, w) in st.walls.iter().enumerate() {
            if !w.exterior {
                continue;
            }
            let len = dist(w.a, w.b);
            if len < 10.0 {
                continue;
            }
            let mid = [(w.a[0] + w.b[0]) / 2.0, (w.a[1] + w.b[1]) / 2.0];
            let dx = (w.b[0] - w.a[0]).abs();
            let dy = (w.b[1] - w.a[1]).abs();
            let ori = if dx >= dy {
                if mid[1] >= scy { "N" } else { "S" }
            } else if mid[0] >= scx {
                "E"
            } else {
                "W"
            };
            wall_dir[wi] = ori;
            if rbox.is_some_and(|rb| !wall_near_box(w.a, w.b, rb, 1200.0)) {
                continue;
            }
            let seg = if ori == "N" || ori == "S" {
                (mid[1], w.a[0].min(w.b[0]), w.a[0].max(w.b[0]))
            } else {
                (mid[0], w.a[1].min(w.b[1]), w.a[1].max(w.b[1]))
            };
            segs_by_ori.get_mut(ori).unwrap().push(seg);
        }

        for (ori, segs) in segs_by_ori {
            let merged_len = merge_collinear_wall_lengths(&segs, 220.0, 20.0);
            let e = by_orientation.get_mut(ori).unwrap();
            e.length_mm += merged_len;
            e.gross_area_m2 += (merged_len / 1000.0) * ch_m;
        }

        for o in &st.openings {
            if !o.exterior {
                continue;
            }
            let ori = o
                .walls
                .first()
                .and_then(|&wi| st.walls.get(wi).filter(|w| w.exterior).map(|_| wall_dir[wi]))
                .unwrap_or_else(|| {
                    if (o.at[1] - scy).abs() >= (o.at[0] - scx).abs() {
                        if o.at[1] >= scy { "N" } else { "S" }
                    } else if o.at[0] >= scx {
                        "E"
                    } else {
                        "W"
                    }
                });
            let h_m = if o.kind == "door" { 2.0 } else { 1.2 };
            let area = (o.width / 1000.0) * h_m;
            let e = by_orientation.get_mut(ori).unwrap();
            e.opening_area_m2 += area;
            e.opening_count += 1;
        }
    }
    for st in by_orientation.values_mut() {
        st.opening_area_m2 = st.opening_area_m2.min(st.gross_area_m2);
        st.net_wall_area_m2 = r2((st.gross_area_m2 - st.opening_area_m2).max(0.0));
        st.length_mm = r0(st.length_mm);
        st.gross_area_m2 = r2(st.gross_area_m2);
        st.opening_area_m2 = r2(st.opening_area_m2);
    }

    // Japanese Wood-Frame Structural Wall Directness Check (上下階壁直下率: 1F vs 2F)
    let structural_check = {
        let low = stories.iter().find(|s| s.story_id == "1F");
        let high = stories.iter().find(|s| s.story_id == "2F");
        if let (Some(s1), Some(s2)) = (low, high) {
            let s1_rbox = indoor_rooms_bbox_reg(&s1.rooms);
            let s2_rbox = indoor_rooms_bbox_reg(&s2.rooms);
            let refs_all: Vec<&RegisteredWall> = s1
                .walls
                .iter()
                .filter(|w| s1_rbox.is_none_or(|rb| wall_near_box(w.a, w.b, rb, 1200.0)))
                .collect();
            let refs_ext: Vec<&RegisteredWall> = refs_all.iter().copied().filter(|w| w.exterior).collect();
            let mut total_len = 0.0;
            let mut aligned_len = 0.0;
            let mut total_ext_len = 0.0;
            let mut aligned_ext_len = 0.0;
            let mut unsupported = Vec::new();
            for w in &s2.walls {
                if s2_rbox.is_some_and(|rb| !wall_near_box(w.a, w.b, rb, 1200.0)) {
                    continue;
                }
                let len = dist(w.a, w.b);
                if len < 50.0 {
                    continue;
                }
                let sup = covered_len_on_wall(w, &refs_all, 65.0);
                total_len += len;
                aligned_len += sup;
                if sup < len * 0.5 {
                    unsupported.push(w.ref_id.clone());
                }
                if w.exterior {
                    let sup_e = covered_len_on_wall(w, &refs_ext, 65.0);
                    total_ext_len += len;
                    aligned_ext_len += sup_e;
                }
            }
            Some(StructuralCheck {
                lower_story: s1.story_id.clone(),
                upper_story: s2.story_id.clone(),
                wall_direct_ratio: if total_len > 0.0 { r3(aligned_len / total_len) } else { 1.0 },
                exterior_wall_direct_ratio: if total_ext_len > 0.0 { r3(aligned_ext_len / total_ext_len) } else { 1.0 },
                supported_wall_length_mm: r0(aligned_len),
                total_upper_wall_length_mm: r0(total_len),
                unsupported_upper_walls: unsupported,
            })
        } else {
            None
        }
    };

    Some(BuildingAssembly {
        module_kind: datum_mg.kind,
        module_mm: datum_mg.module_mm,
        half_module_mm: datum_mg.half_module_mm,
        alignment_basis: datum_mg.alignment_basis,
        stories,
        vertical_links,
        envelope: EnvelopeSummary {
            foundation_area_m2: r2(foundation_area_m2),
            lower_roof_area_m2: r2(lower_roof_m2),
            upper_roof_area_m2: r2(upper_roof_m2),
            overhang_floor_area_m2: r2(overhang_floor_m2),
            total_roof_ceiling_area_m2: r2(lower_roof_m2 + upper_roof_m2),
            total_conditioned_floor_area_m2: r2(total_conditioned_floor_area_m2),
            total_conditioned_volume_m3: r2(total_conditioned_volume_m3),
            by_orientation,
        },
        structural_check,
    })
}

pub fn module_grid_json(mg: &ModuleGrid) -> Value {
    let pt = |p: P| Value::Arr(vec![r0(p[0]).into(), r0(p[1]).into()]);
    let axis_json = |a: &GridAxis| -> Value {
        Obj::new()
            .with("label", a.label.as_str())
            .with("pos", r0(a.pos))
            .with("source", a.source)
            .with("a", pt(a.a))
            .with("b", pt(a.b))
            .into()
    };
    Obj::new()
        .with("kind", mg.kind)
        .with("moduleMm", mg.module_mm)
        .with("halfModuleMm", mg.half_module_mm)
        .with("alignmentBasis", mg.alignment_basis)
        .with("origin", pt(mg.origin))
        .with("spanModules", Value::Arr(vec![mg.span_modules[0].into(), mg.span_modules[1].into()]))
        .with("confidence", mg.confidence)
        .with("pitchesX", Value::Arr(mg.pitches_x.iter().copied().map(Value::from).collect()))
        .with("pitchesY", Value::Arr(mg.pitches_y.iter().copied().map(Value::from).collect()))
        .with("axesX", Value::Arr(mg.axes_x.iter().map(axis_json).collect()))
        .with("axesY", Value::Arr(mg.axes_y.iter().map(axis_json).collect()))
        .with("offGridWalls", Value::Arr(mg.off_grid_walls.iter().map(|i| Value::from(format!("wall:{}", i + 1))).collect()))
        .into()
}

impl BuildingAssembly {
    pub fn to_json(&self) -> Value {
        let pt = |p: P| Value::Arr(vec![r0(p[0]).into(), r0(p[1]).into()]);
        let boxv = |b: B| Value::Arr(b.iter().map(|v| Value::from(r0(*v))).collect());

        let stories_v: Vec<Value> = self
            .stories
            .iter()
            .map(|s| {
                let rooms_v: Vec<Value> = s
                    .rooms
                    .iter()
                    .map(|r| {
                        Obj::new()
                            .with("ref", r.ref_id.as_str())
                            .with("names", Value::Arr(r.names.iter().map(|n| Value::from(n.as_str())).collect()))
                            .with("zoneKind", r.zone_kind)
                            .with("areaM2", r2(r.area_m2))
                            .with("labelAreaM2", r.label_area_m2.map(r2))
                            .with("bbox", boxv(r.bbox))
                            .into()
                    })
                    .collect();
                let walls_v: Vec<Value> = s
                    .walls
                    .iter()
                    .map(|w| {
                        Obj::new()
                            .with("ref", w.ref_id.as_str())
                            .with("a", pt(w.a))
                            .with("b", pt(w.b))
                            .with("thickness", r0(w.thickness))
                            .with("exterior", w.exterior)
                            .with("onModule", w.on_module)
                            .with("gridAxis", w.grid_axis.map(|c| c.to_string()))
                            .with("gridCoord", w.grid_coord)
                            .into()
                    })
                    .collect();
                Obj::new()
                    .with("id", s.story_id.as_str())
                    .with("kind", s.story_kind)
                    .with("sourceFile", s.source_file.as_deref())
                    .with("viewRef", s.view_ref.as_str())
                    .with("scale", s.scale)
                    .with("elevationFlMm", s.elevation_fl_mm.map(r0))
                    .with("storyHeightMm", s.story_height_mm.map(r0))
                    .with("ceilingHeightMm", r0(s.ceiling_height_mm))
                    .with("chSource", s.ch_source)
                    .with("floorAreaM2", s.floor_area_m2)
                    .with("bbox", boxv(s.bbox))
                    .with(
                        "registration",
                        Obj::new()
                            .with("offset", pt(s.registration.offset))
                            .with("method", s.registration.method)
                            .with("confidence", s.registration.confidence)
                            .with("residualMm", s.registration.residual_mm),
                    )
                    .with("roomCount", s.rooms.len())
                    .with("wallCount", s.walls.len())
                    .with("openingCount", s.openings.len())
                    .with("axesX", Value::Arr(s.axes_x.iter().map(|a| Obj::new().with("label", a.label.as_str()).with("pos", r0(a.pos)).with("a", pt(a.a)).with("b", pt(a.b)).with("source", a.source).into()).collect()))
                    .with("axesY", Value::Arr(s.axes_y.iter().map(|a| Obj::new().with("label", a.label.as_str()).with("pos", r0(a.pos)).with("a", pt(a.a)).with("b", pt(a.b)).with("source", a.source).into()).collect()))
                    .with("rooms", rooms_v)
                    .with("walls", walls_v)
                    .into()
            })
            .collect();

        let links_v: Vec<Value> = self
            .vertical_links
            .iter()
            .map(|l| {
                Obj::new()
                    .with("kind", l.kind)
                    .with("lowerStory", l.lower_story.as_str())
                    .with("upperStory", l.upper_story.as_str())
                    .with("overlapAreaM2", l.overlap_area_m2)
                    .with("deltaZMm", l.delta_z_mm)
                    .with("bbox", boxv(l.bbox))
                    .with("lowerRooms", Value::Arr(l.lower_room_refs.iter().map(|r| Value::from(r.as_str())).collect()))
                    .with("upperRooms", Value::Arr(l.upper_room_refs.iter().map(|r| Value::from(r.as_str())).collect()))
                    .into()
            })
            .collect();

        let mut ori_obj = Obj::new();
        for (dir, st) in &self.envelope.by_orientation {
            ori_obj.set(
                *dir,
                Obj::new()
                    .with("lengthMm", st.length_mm)
                    .with("grossAreaM2", st.gross_area_m2)
                    .with("openingAreaM2", st.opening_area_m2)
                    .with("netWallAreaM2", st.net_wall_area_m2)
                    .with("openingCount", st.opening_count),
            );
        }

        let env_v = Obj::new()
            .with("foundationAreaM2", self.envelope.foundation_area_m2)
            .with("lowerRoofAreaM2", self.envelope.lower_roof_area_m2)
            .with("upperRoofAreaM2", self.envelope.upper_roof_area_m2)
            .with("overhangFloorAreaM2", self.envelope.overhang_floor_area_m2)
            .with("totalRoofCeilingAreaM2", self.envelope.total_roof_ceiling_area_m2)
            .with("totalConditionedFloorAreaM2", self.envelope.total_conditioned_floor_area_m2)
            .with("totalConditionedVolumeM3", self.envelope.total_conditioned_volume_m3)
            .with("exteriorWallsByOrientation", ori_obj);

        let sc_v = match &self.structural_check {
            Some(sc) => Obj::new()
                .with("lowerStory", sc.lower_story.as_str())
                .with("upperStory", sc.upper_story.as_str())
                .with("wallDirectRatio", sc.wall_direct_ratio)
                .with("exteriorWallDirectRatio", sc.exterior_wall_direct_ratio)
                .with("supportedWallLengthMm", sc.supported_wall_length_mm)
                .with("totalUpperWallLengthMm", sc.total_upper_wall_length_mm)
                .with(
                    "unsupportedUpperWalls",
                    Value::Arr(sc.unsupported_upper_walls.iter().map(|s| Value::from(s.as_str())).collect()),
                )
                .into(),
            None => Value::Null,
        };

        Obj::new()
            .with("units", "building-mm")
            .with(
                "module",
                Obj::new()
                    .with("kind", self.module_kind)
                    .with("moduleMm", self.module_mm)
                    .with("halfModuleMm", self.half_module_mm)
                    .with("alignmentBasis", self.alignment_basis),
            )
            .with("stories", stories_v)
            .with("verticalLinks", links_v)
            .with("envelope", env_v)
            .with("structuralCheck", sc_v)
            .into()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn consensus_offset_rejects_outlier_and_opening_tags() {
        assert!(is_opening_tag_label("W01"));
        assert!(is_opening_tag_label("D02"));
        assert!(!is_opening_tag_label("X1"));
        assert!(!is_opening_tag_label("Y10"));

        let deltas = [-1118.0, -1118.0, -1118.0, 9000.0];
        let (mean, res, cnt) = consensus_offset(&deltas, 80.0).unwrap();
        assert_eq!(cnt, 3);
        assert!((mean - (-1118.0)).abs() < 1e-6);
        assert!(res < 1e-6);
    }

    #[test]
    fn collinear_wall_dedup_and_near_box_filter() {
        // Two overlapping exterior bands spaced 150 mm apart on the same wall line (10m total, not 20m)
        let segs = vec![
            (0.0, 0.0, 6000.0),
            (150.0, 2000.0, 10000.0),
            // Separate stepped facade 910 mm away (4m) -> must NOT merge
            (910.0, 0.0, 4000.0),
        ];
        let merged = merge_collinear_wall_lengths(&segs, 220.0, 20.0);
        assert!((merged - 14000.0).abs() < 1e-6, "got {merged}");

        let rb = [0.0, 0.0, 10000.0, 8000.0];
        assert!(wall_near_box([0.0, -300.0], [10000.0, -300.0], rb, 1200.0));
        assert!(!wall_near_box([0.0, -3000.0], [10000.0, -3000.0], rb, 1200.0));
    }
}
