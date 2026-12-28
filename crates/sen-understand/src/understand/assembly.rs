//! Phase 2 / L3 Multi-Story 2.5D/3D Building Assembly Engine.
//!
//! Combines multiple views (from one multi-view sheet or multiple `.jww`/`.jwc` files) into a
//! unified Building `(X, Y, Z)` coordinate system anchored at the datum story's `通り芯` origin,
//! linking floors vertically (`吹抜`, `階段`, `floor-ceiling`), decomposing the 3D thermal envelope
//! (`基礎床`, `下屋屋根`, `最上階天井`, `オーバーハング床`, `N/E/S/W 外壁・開口`), and checking
//! Japanese wood-frame structural wall directness (`上下階壁直下率`).

use super::foundation::{analyze_foundation, FoundationAnalysis};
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
    pub door_subtype: &'static str,
    pub sash_code: Option<String>,
    pub is_entrance_door: bool,
    pub orientation: &'static str,
    pub owner_room_ref: Option<String>,
    pub at: P,
    pub width: f64,
    pub exterior: bool,
    pub walls: Vec<usize>,
}

#[derive(Clone, Debug)]
pub struct RegisteredOpenBoundary {
    pub room_a_ref: String,
    pub room_b_ref: String,
    pub width_mm: f64,
    pub at: P,
    pub transom_drop_mm: f64,
}

#[derive(Clone, Debug)]
pub struct RegisteredChase {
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
    pub room_ref: Option<String>,
    pub hidden_zone_kind: &'static str,
    pub straight_vertical: bool,
    pub loss_factor: f64,
}

#[derive(Clone, Debug)]
pub struct RegisteredColumn {
    pub at: P,
    pub width_mm: f64,
    pub depth_mm: f64,
    pub is_through: bool,
}

#[derive(Clone, Debug)]
pub struct RegisteredStair {
    pub steps: usize,
    pub pitch_mm: f64,
    pub width_mm: f64,
    pub bbox: B,
}

#[derive(Clone, Debug, Default)]
pub struct SectionSummary {
    pub has_section_view: bool,
    pub sill_height_mm: Option<f64>,
    pub inter_floor_mm: Option<f64>,
    pub eave_level_mm: Option<f64>,
    pub exhaust_tower_m: Option<f64>,
    pub eave_overhang_mm: Option<f64>,
    pub roof_pitch_rise_per_10: Option<f64>,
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
    pub wall_height_m: f64,
    pub ceiling_height_mm: f64,
    pub ch_source: &'static str,
    pub north_angle_deg: Option<f64>,
    pub registration: RegistrationInfo,
    pub module_grid: ModuleGrid,
    pub axes_x: Vec<GridAxis>,
    pub axes_y: Vec<GridAxis>,
    pub walls: Vec<RegisteredWall>,
    pub openings: Vec<RegisteredOpening>,
    pub open_boundaries: Vec<RegisteredOpenBoundary>,
    pub chases: Vec<RegisteredChase>,
    pub columns: Vec<RegisteredColumn>,
    pub stairs: Vec<RegisteredStair>,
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
    pub projected_roof_area_m2: f64,
    pub roof_slope_factor: f64,
    pub overhang_floor_area_m2: f64,
    pub total_roof_ceiling_area_m2: f64,
    pub total_conditioned_floor_area_m2: f64,
    pub total_conditioned_volume_m3: f64,
    pub entrance_door_area_m2: f64,
    pub entrance_door_orientation: &'static str,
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
    pub section_summary: SectionSummary,
    pub foundation: Option<FoundationAnalysis>,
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
    if t.contains("基礎") || t.contains("床下区画") || t.contains("床下平面") || t.contains("床下区割") {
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

fn is_crawlspace_label(s: &str) -> bool {
    let t = s.trim();
    ["給気室", "熱源室", "床下", "人通口", "基礎", "床下AC", "床下暖房", "放熱器"]
        .iter()
        .any(|k| t.contains(k))
}

fn is_non_crawlspace_room_label(s: &str) -> bool {
    let t = s.trim();
    [
        "LDK", "DK", "リビング", "ダイニング", "キッチン", "洋室", "和室", "寝室", "書斎",
        "玄関", "ホール", "廊下", "洗面", "脱衣", "浴室", "トイレ", "便所", "UB",
        "収納", "押入", "物入", "納戸", "SIC", "WIC", "FCL", "SCL", "階段", "パントリー",
        "ランドリー", "ユーティリティ", "UT", "土間", "ポーチ", "バルコニー", "ベランダ",
    ]
    .iter()
    .any(|k| t.contains(k))
}

fn detect_story(flat: &Flat, v: &View, source_file: Option<&str>, has_habitable: bool, room_names: &[&str]) -> (&'static str, &'static str, i32, bool) {
    if v.kind == "foundation" && !has_habitable {
        return ("FND", "foundation", 0, true);
    }
    if !has_habitable {
        let mut saw_crawl = false;
        let mut saw_other = false;
        for nm in room_names {
            if is_crawlspace_label(nm) {
                saw_crawl = true;
            } else if is_non_crawlspace_room_label(nm) {
                saw_other = true;
            }
        }
        if saw_crawl && !saw_other {
            return ("FND", "foundation", 0, true);
        }
    }
    if let Some(title) = &v.title {
        if let Some((id, kind, ord)) = norm_story_tag(title) {
            if !(has_habitable && id == "FND") {
                return (id, kind, ord, true);
            }
        }
    }
    if let Some(fname) = source_file {
        let base_fn = fname.rsplit(['/', '\\']).next().unwrap_or(fname);
        if base_fn.contains("基礎") && !base_fn.contains("平面") {
            return ("FND", "foundation", 0, true);
        }
        if let Some((id, kind, ord)) = norm_story_tag(base_fn) {
            if !(has_habitable && id == "FND") {
                return (id, kind, ord, true);
            }
        }
    }
    // Short heading text inside the view
    for &pi in &v.prims {
        if let Shape::Text { text, .. } = &flat.prims[pi].shape {
            let t_fold = super::prim::fold(text);
            let t_comp: String = t_fold.chars().filter(|c| !c.is_whitespace()).collect();
            if t_comp.chars().count() <= 18
                && !t_comp.contains("変更履歴")
                && (t_comp.contains("平面") || t_comp.contains("階") || t_comp.contains('F') || t_comp.contains("小屋裏") || t_comp.contains("ロフト"))
            {
                if let Some((id, kind, ord)) = norm_story_tag(&t_comp) {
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
    model: &'a Model,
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

fn outward_orientation(vec: [f64; 2], north_angle_deg: Option<f64>) -> &'static str {
    // north_angle_deg = 90.0 means +Y is North (default). Rotate vector to true-North frame.
    let rot_rad = (90.0 - north_angle_deg.unwrap_or(90.0)).to_radians();
    let (c, s) = (rot_rad.cos(), rot_rad.sin());
    let vx = vec[0] * c - vec[1] * s;
    let vy = vec[0] * s + vec[1] * c;
    let ang = vy.atan2(vx).to_degrees(); // 90=N, 0=E, -90=S, +-180=W
    let cw_from_n = ((90.0 - ang) % 360.0 + 360.0) % 360.0;
    if cw_from_n < 22.5 || cw_from_n >= 337.5 {
        "N"
    } else if cw_from_n < 67.5 {
        "NE"
    } else if cw_from_n < 112.5 {
        "E"
    } else if cw_from_n < 157.5 {
        "SE"
    } else if cw_from_n < 202.5 {
        "S"
    } else if cw_from_n < 247.5 {
        "SW"
    } else if cw_from_n < 292.5 {
        "W"
    } else {
        "NW"
    }
}

fn bbox_overlap_area_m2(a: B, b: B) -> f64 {
    let ox = (a[2].min(b[2]) - a[0].max(b[0])).max(0.0);
    let oy = (a[3].min(b[3]) - a[1].max(b[1])).max(0.0);
    (ox * oy) / 1.0e6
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

type AxisLabelList = Vec<(String, f64)>;

fn collect_on_paper_grid_labels(model: &Model, target_scale: f64) -> (AxisLabelList, AxisLabelList) {
    let flat = &model.flat;
    let p_frame = flat.paper.map(|(_, b)| {
        let (pw, ph) = ((b[2] - b[0]) * 0.06, (b[3] - b[1]) * 0.06);
        [b[0] - pw, b[1] - ph, b[2] + pw, b[3] + ph]
    });
    let is_axis_lbl = |t: &str| -> bool {
        let s = t.trim();
        if s.is_empty() || s.chars().count() > 3 || is_opening_tag_label(s) {
            return false;
        }
        const IROHA: &[char] = &[
            'い', 'ろ', 'は', 'に', 'ほ', 'へ', 'と', 'ち', 'り', 'ぬ', 'る', 'を',
            'イ', 'ロ', 'ハ', 'ニ', 'ホ', 'ヘ', 'ト', 'チ', 'リ', 'ヌ',
        ];
        if s.chars().count() == 1 && IROHA.contains(&s.chars().next().unwrap()) {
            return true;
        }
        if s.chars().all(|c| c.is_ascii_digit()) && s.len() <= 2 {
            return true;
        }
        let b = s.as_bytes();
        (b[0].eq_ignore_ascii_case(&b'X') || b[0].eq_ignore_ascii_case(&b'Y'))
            && s.len() >= 2
            && s[1..].chars().all(|c| c.is_ascii_digit())
    };
    let mut circles: Vec<(P, f64)> = Vec::new();
    let mut texts: Vec<(P, String)> = Vec::new();
    for p in &flat.prims {
        let g = p.group as usize;
        if g >= 16 {
            continue;
        }
        let sc = flat.scales[g];
        if !sc.is_finite() || (sc / target_scale.max(1.0) - 1.0).abs() > 0.02 {
            continue;
        }
        let mid = p.mid();
        if let Some(f) = p_frame {
            if !super::prim::inside(f, [mid[0] / sc, mid[1] / sc]) {
                continue;
            }
        }
        match &p.shape {
            Shape::Arc { c, r, full: true, .. } if *r >= 1.0 * sc && *r <= 14.0 * sc => {
                circles.push((*c, *r));
            }
            Shape::Text { text, .. } if is_axis_lbl(text) => {
                texts.push((mid, text.trim().to_ascii_uppercase()));
            }
            _ => {}
        }
    }
    if circles.is_empty() || texts.is_empty() {
        return (Vec::new(), Vec::new());
    }
    // Pair each circle bubble with its closest label, then classify X vs Y axis by outlier band
    let mut paired: Vec<(P, String)> = Vec::new();
    for (c, r) in &circles {
        if let Some((pt, lbl)) = texts
            .iter()
            .filter(|(p, _)| dist(*p, *c) <= r * 1.2)
            .min_by(|a, b| dist(a.0, *c).total_cmp(&dist(b.0, *c)))
        {
            let _ = pt;
            paired.push((*c, lbl.clone()));
        }
    }
    if paired.len() < 4 {
        return (Vec::new(), Vec::new());
    }
    let min_x = paired.iter().map(|p| p.0[0]).fold(f64::INFINITY, f64::min);
    let max_x = paired.iter().map(|p| p.0[0]).fold(f64::NEG_INFINITY, f64::max);
    let min_y = paired.iter().map(|p| p.0[1]).fold(f64::INFINITY, f64::min);
    let max_y = paired.iter().map(|p| p.0[1]).fold(f64::NEG_INFINITY, f64::max);
    let span_x = (max_x - min_x).max(1.0);
    let span_y = (max_y - min_y).max(1.0);
    let mut xs = Vec::new();
    let mut ys = Vec::new();
    for (c, lbl) in paired {
        let on_top_bot = (c[1] - min_y).abs() < span_y * 0.08 || (c[1] - max_y).abs() < span_y * 0.08;
        let on_left_right = (c[0] - min_x).abs() < span_x * 0.08 || (c[0] - max_x).abs() < span_x * 0.08;
        if on_top_bot && !on_left_right && !xs.iter().any(|(l, _)| l == &lbl) {
            xs.push((lbl, c[0]));
        } else if on_left_right && !on_top_bot && !ys.iter().any(|(l, _)| l == &lbl) {
            ys.push((lbl, c[1]));
        }
    }
    (xs, ys)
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

fn box_overlap_frac_min(a: B, b: B) -> f64 {
    let iw = (a[2].min(b[2]) - a[0].max(b[0])).max(0.0);
    let ih = (a[3].min(b[3]) - a[1].max(b[1])).max(0.0);
    let inter = iw * ih;
    if inter <= 0.0 {
        return 0.0;
    }
    let aa = (a[2] - a[0]).max(0.0) * (a[3] - a[1]).max(0.0);
    let ba = (b[2] - b[0]).max(0.0) * (b[3] - b[1]).max(0.0);
    let min_a = aa.min(ba).max(1e-9);
    inter / min_a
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
                    let base_fn = src_file.map(|n| n.rsplit(['/', '\\']).next().unwrap_or(n)).unwrap_or("");
                    if !base_fn.contains("平面") && !base_fn.contains("基礎") && ["立面", "断面", "矩計", "配置", "展開", "建物概要"].iter().any(|k| base_fn.contains(k)) {
                        continue;
                    }
                    let fname_is_fnd = base_fn.contains("基礎");
                    let explicit_fnd_title = v.title.as_deref().is_some_and(|t| {
                        (t.contains("基礎伏図") || t.contains("床下区画") || t.contains("床下区割"))
                            && !t.contains("変更履歴")
                    });
                    if v.kind == "foundation" && !v.on_paper && !fname_is_fnd && !explicit_fnd_title {
                        continue;
                    }
                    let pl = plan(&model.flat, v, &model.roles[vi]);
                    let explicit_plan_title = v.title.as_deref().is_some_and(|t| {
                        (t.contains("1階平面") || t.contains("2階平面") || t.contains("3階平面"))
                            && !t.contains("変更履歴")
                    });
                    if pl.rooms.is_empty() && (!v.on_paper && !explicit_plan_title || pl.walls.len() < 4) {
                        continue;
                    }
                    if v.kind == "foundation" {
                        let fnd_area: f64 = pl.rooms.iter().map(|r| r.area).sum();
                        if fnd_area < 12.0 && !fname_is_fnd && pl.walls.len() < 8 {
                            continue;
                        }
                    }
                    let has_habitable = pl.rooms.iter().any(|r| r.zone_kind == "habitable");
                    let room_name_refs: Vec<&str> = pl
                        .rooms
                        .iter()
                        .flat_map(|r| r.names.iter().map(String::as_str))
                        .collect();
                    let (sid, skind, sord, explicit_story) =
                        detect_story(&model.flat, v, *src_file, has_habitable, &room_name_refs);
                    let has_entry = v.prims.iter().any(|&i| {
                        matches!(&model.flat.prims[i].shape, Shape::Text { text, .. } if text.contains("玄関") || text.contains("ポーチ"))
                    });
                    let ch_note_mm = extract_ch_notes(&model.flat, &v.prims)
                        .first()
                        .map(|n| n.ch_mm);
                    snaps.push(PlanSnapshot {
                        source_file: *src_file,
                        model,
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
    let floor_ids_with_rooms: std::collections::HashSet<String> = snaps
        .iter()
        .filter(|s| s.story_kind == "floor" && !s.plan.rooms.is_empty())
        .map(|s| s.story_id.clone())
        .collect();
    if !floor_ids_with_rooms.is_empty() {
        snaps.retain(|s| s.story_kind != "floor" || !s.plan.rooms.is_empty() || !floor_ids_with_rooms.contains(&s.story_id));
    }

    // Filter out off-paper copy-pasted scratch/reference houses when the same file has on-paper plan views
    let files_with_on_paper_plan: std::collections::HashSet<Option<&str>> = snaps
        .iter()
        .filter(|s| s.view.on_paper && s.story_kind == "floor" && !s.plan.rooms.is_empty())
        .map(|s| s.source_file)
        .collect();
    let on_paper_explicit_ids: std::collections::HashSet<(Option<&str>, String)> = snaps
        .iter()
        .filter(|s| s.view.on_paper && s.explicit_story)
        .map(|s| (s.source_file, s.story_id.clone()))
        .collect();
    if !files_with_on_paper_plan.is_empty() {
        snaps.retain(|s| {
            if s.view.on_paper || !files_with_on_paper_plan.contains(&s.source_file) {
                return true;
            }
            if !s.explicit_story {
                return false;
            }
            if on_paper_explicit_ids.contains(&(s.source_file, s.story_id.clone())) {
                return false;
            }
            // Reject views sitting far outside the printable sheet frame unless they carry an explicit multi-sheet story title (e.g. side-by-side A3 sheets up to 4 pages = 1700 mm)
            let sc = s.view.scale.max(1.0);
            let pb = [s.view.bbox[0] / sc, s.view.bbox[1] / sc, s.view.bbox[2] / sc, s.view.bbox[3] / sc];
            let pbox = s.model.flat.paper.map(|(_, b)| b).unwrap_or([-210.0, -148.5, 210.0, 148.5]);
            let has_plan_title = s.view.title.as_deref().is_some_and(|t| {
                (t.contains("平面") || t.contains("基礎伏図")) && !t.contains("変更履歴")
            });
            let max_margin = if has_plan_title && s.plan.rooms.len() >= 3 { 1800.0 } else { 260.0 };
            let far_off = pb[2] < pbox[0] - max_margin
                || pb[0] > pbox[2] + max_margin
                || pb[3] < pbox[1] - max_margin
                || pb[1] > pbox[3] + max_margin;
            if far_off {
                return false;
            }
            let is_commercial_scratch = s.view.prims.iter().any(|&pi| {
                matches!(
                    &s.model.flat.prims[pi].shape,
                    Shape::Text { text, .. }
                        if text.contains("美容室") || text.contains("店舗") || text.contains("テナント")
                )
            });
            !is_commercial_scratch
        });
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

    // Aggregate Z levels, section CH notes, exhaust tower, eaves, sill & roof pitch
    let mut fl_by_story: HashMap<String, f64> = HashMap::new();
    let mut sec_ch_all: Vec<(Option<String>, f64)> = Vec::new();
    let mut sec_summary = SectionSummary::default();
    for sec in &sections {
        if !sec.levels.is_empty() {
            sec_summary.has_section_view = true;
        }
        for lvl in &sec.levels {
            let z = lvl.stated.or(lvl.measured);
            if let Some(zv) = z {
                match lvl.name.as_str() {
                    "1FL" => { fl_by_story.entry("1F".to_owned()).or_insert(zv); }
                    "2FL" => { fl_by_story.entry("2F".to_owned()).or_insert(zv); }
                    "3FL" => { fl_by_story.entry("3F".to_owned()).or_insert(zv); }
                    "基礎天端" => { fl_by_story.entry("FND".to_owned()).or_insert(zv); }
                    "軒高" => { sec_summary.eave_level_mm.get_or_insert(zv); }
                    _ => {}
                }
            }
        }
        if sec_summary.sill_height_mm.is_none() {
            sec_summary.sill_height_mm = sec.sill_height_mm;
        }
        if sec_summary.exhaust_tower_m.is_none() {
            sec_summary.exhaust_tower_m = sec.exhaust_tower_m;
        }
        if sec_summary.eave_overhang_mm.is_none() {
            sec_summary.eave_overhang_mm = sec.eave_overhang_mm;
        }
        if sec_summary.roof_pitch_rise_per_10.is_none() {
            sec_summary.roof_pitch_rise_per_10 = sec.pitches.first().map(|p| p.rise_per_10);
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
    if sec_summary.sill_height_mm.is_none() {
        if let Some(zfnd) = fl_by_story.get("FND") {
            let diff = z_1f - zfnd;
            if (50.0..=400.0).contains(&diff) {
                sec_summary.sill_height_mm = Some(r0(diff));
            }
        }
    }
    let ch1_est = sec_ch_all
        .iter()
        .find(|(st, _)| st.as_deref() == Some("1F"))
        .or_else(|| sec_ch_all.first())
        .map(|(_, v)| *v)
        .unwrap_or(2400.0);
    if fl_by_story.contains_key("2F") {
        let inter = (z_2f - z_1f - ch1_est).clamp(200.0, 900.0);
        sec_summary.inter_floor_mm = Some(r0(inter));
    }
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

    let datum_rbox_opt = super::prim::bbox(
        snaps[datum_idx]
            .plan
            .rooms
            .iter()
            .filter(|r| r.zone_kind != "exterior")
            .flat_map(|r| [[r.bbox[0], r.bbox[1]], [r.bbox[2], r.bbox[3]]]),
    );
    let datum_core_box = datum_rbox_opt.unwrap_or(snaps[datum_idx].view.bbox);
    let snap_core_box = |s: &PlanSnapshot<'_>| -> B {
        super::prim::bbox(
            s.plan
                .rooms
                .iter()
                .filter(|r| r.zone_kind != "exterior")
                .flat_map(|r| [[r.bbox[0], r.bbox[1]], [r.bbox[2], r.bbox[3]]]),
        )
        .unwrap_or(s.view.bbox)
    };
    let collect_view_grid_labels = |s: &PlanSnapshot<'_>| -> (AxisLabelList, AxisLabelList) {
        let mut xs: AxisLabelList = Vec::new();
        let mut ys: AxisLabelList = Vec::new();
        let rb = snap_core_box(s);
        let pad_x = (rb[2] - rb[0]).max(3000.0) * 0.6;
        let pad_y = (rb[3] - rb[1]).max(3000.0) * 0.6;
        let search_bb = [rb[0] - pad_x, rb[1] - pad_y, rb[2] + pad_x, rb[3] + pad_y];
        for &pi in &s.view.prims {
            let Shape::Text { at, end, text, .. } = &s.model.flat.prims[pi].shape else { continue };
            let mid = [(at[0] + end[0]) * 0.5, (at[1] + end[1]) * 0.5];
            if !super::prim::inside(search_bb, mid) { continue; }
            let up = text.trim().to_ascii_uppercase();
            let b = up.as_bytes();
            if up.len() >= 2 && up.len() <= 3 && b[1..].iter().all(|c| c.is_ascii_digit()) {
                if b[0] == b'X' && (mid[1] > rb[3] - 200.0 || mid[1] < rb[1] + 200.0) && !xs.iter().any(|(l, _)| l == &up) {
                    xs.push((up, mid[0]));
                } else if b[0] == b'Y' && (mid[0] < rb[0] + 200.0 || mid[0] > rb[2] - 200.0) && !ys.iter().any(|(l, _)| l == &up) {
                    ys.push((up, mid[1]));
                }
            }
        }
        (xs, ys)
    };
    let datum_view_labels = collect_view_grid_labels(&snaps[datum_idx]);
    let has_upper_floor = snaps.iter().any(|s| s.story_kind == "floor" && s.story_order >= 2);
    let mut foundation: Option<FoundationAnalysis> = None;
    let mut stories = Vec::with_capacity(snaps.len());
    for (idx, sn) in snaps.iter().enumerate() {
        let cur_core_box = snap_core_box(sn);
        let reg = if idx == datum_idx {
            RegistrationInfo {
                offset: datum_offset,
                method: "datum",
                confidence: 1.0,
                residual_mm: 0.0,
            }
        } else if sn.source_file == snaps[datum_idx].source_file
            && (sn.view.scale - snaps[datum_idx].view.scale).abs() <= 0.5
            && box_overlap_frac_min(cur_core_box, datum_core_box) >= 0.25
        {
            RegistrationInfo {
                offset: datum_offset,
                method: "same-file-origin",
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

            // Also check per-view & cross-group 通り芯 labels (handles multi-sheet off-paper plans whose X1..Xn/Y1..Yn text labels sit beside the plan)
            let cross_grid_consensus = if grid_consensus.is_none() {
                let c_view_labels = collect_view_grid_labels(sn);
                let mut vx_ds = Vec::new();
                let mut vy_ds = Vec::new();
                for (lbl, pos) in &datum_view_labels.0 {
                    if let Some((_, cpos)) = c_view_labels.0.iter().find(|(cl, _)| cl == lbl) {
                        vx_ds.push((pos + datum_offset[0]) - cpos);
                    }
                }
                for (lbl, pos) in &datum_view_labels.1 {
                    if let Some((_, cpos)) = c_view_labels.1.iter().find(|(cl, _)| cl == lbl) {
                        vy_ds.push((pos + datum_offset[1]) - cpos);
                    }
                }
                let view_hit = match (consensus_offset(&vx_ds, 60.0), consensus_offset(&vy_ds, 60.0)) {
                    (Some((dx, rx, ix)), Some((dy, ry, iy)))
                        if ix >= 2 && iy >= 2 && rx.hypot(ry) <= 60.0 =>
                    {
                        Some((dx, dy, r2(rx.hypot(ry))))
                    }
                    _ => None,
                };
                if view_hit.is_some() {
                    view_hit
                } else {
                    let d_labels = collect_on_paper_grid_labels(snaps[datum_idx].model, snaps[datum_idx].view.scale);
                    let c_labels = collect_on_paper_grid_labels(sn.model, sn.view.scale);
                    let mut x_ds = Vec::new();
                    let mut y_ds = Vec::new();
                    for (lbl, pos) in &d_labels.0 {
                        if let Some((_, cpos)) = c_labels.0.iter().find(|(cl, _)| cl == lbl) {
                            x_ds.push((pos + datum_offset[0]) - cpos);
                        }
                    }
                    for (lbl, pos) in &d_labels.1 {
                        if let Some((_, cpos)) = c_labels.1.iter().find(|(cl, _)| cl == lbl) {
                            y_ds.push((pos + datum_offset[1]) - cpos);
                        }
                    }
                    match (consensus_offset(&x_ds, 50.0), consensus_offset(&y_ds, 50.0)) {
                        (Some((dx, rx, ix)), Some((dy, ry, iy)))
                            if ix >= 2 && iy >= 2 && rx.hypot(ry) <= 50.0 =>
                        {
                            Some((dx, dy, r2(rx.hypot(ry))))
                        }
                        _ => None,
                    }
                }
            } else {
                None
            };

            if let Some((dx, dy, residual_mm)) = grid_consensus.or(cross_grid_consensus) {
                RegistrationInfo {
                    offset: [dx, dy],
                    method: "grid-labels",
                    confidence: 0.98,
                    residual_mm,
                }
            } else {
                // Evaluate shared-origin candidate (`rel_offset = (0, 0)`) directly against walls & stairs
                let score_offset = |dx: f64, dy: f64, cur_stairs: &[B]| -> (f64, f64, f64) {
                    let mut score = 0.0;
                    let mut ext_ov = 0.0;
                    let mut ext_tot = 0.0;
                    for w in &sn.plan.walls {
                        let wa = [w.a[0] + dx, w.a[1] + dy];
                        let wb = [w.b[0] + dx, w.b[1] + dy];
                        let w_ext = w.exterior == Some(true);
                        if w_ext {
                            ext_tot += dist(wa, wb);
                        }
                        for (da, db, d_ext) in &datum_walls_shifted {
                            let ov = seg_overlap_len(wa, wb, *da, *db, 65.0);
                            if ov > 0.0 {
                                let mult = if w_ext && *d_ext { 2.0 } else { 1.0 };
                                score += ov * mult;
                                if w_ext && *d_ext {
                                    ext_ov += ov;
                                }
                            }
                        }
                    }
                    for ds in &datum_stairs {
                        for cs in cur_stairs {
                            score += 3000.0 * box_iou(*ds, shift_box(*cs, dx, dy));
                        }
                    }
                    (score, ext_ov, ext_tot)
                };

                let cur_stairs = stair_boxes_of(&sn.plan);
                let half = datum_mg.half_module_mm;
                let base_dx = -sn.plan.module_grid.origin[0];
                let base_dy = -sn.plan.module_grid.origin[1];
                let shared_dx = datum_offset[0];
                let shared_dy = datum_offset[1];
                let (shared_score, shared_ext_ov, shared_ext_tot) = score_offset(shared_dx, shared_dy, &cur_stairs);
                let shared_strong = sn.source_file != snaps[datum_idx].source_file
                    && shared_ext_tot > 2000.0
                    && shared_ext_ov >= shared_ext_tot * 0.45;

                // Tier 2: stairwell / void shaft anchor snapped to half-module
                if !datum_stairs.is_empty() && !cur_stairs.is_empty() && !shared_strong {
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
                            let (score, _, _) = score_offset(dx, dy, &cur_stairs);
                            if score > best.0 {
                                best = (score, [dx, dy]);
                            }
                        }
                    }
                    if shared_strong && shared_score >= best.0 * 0.90 {
                        RegistrationInfo {
                            offset: [shared_dx, shared_dy],
                            method: "shared-origin",
                            confidence: 0.95,
                            residual_mm: 0.0,
                        }
                    } else {
                        RegistrationInfo {
                            offset: best.1,
                            method: "exterior-corner-module",
                            confidence: 0.72,
                            residual_mm: 0.0,
                        }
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
            .map(|(i, o)| {
                let owner_room_ref = o
                    .sides
                    .iter()
                    .flatten()
                    .copied()
                    .filter(|&ri| sn.plan.rooms.get(ri).is_some_and(|r| r.zone_kind != "exterior"))
                    .map(|ri| format!("{}:room:{}", sn.story_id, ri + 1))
                    .next();
                let scx = (sn.view.bbox[0] + sn.view.bbox[2]) / 2.0;
                let scy = (sn.view.bbox[1] + sn.view.bbox[3]) / 2.0;
                let out_vec = if let Some(&wi) = o.walls.first() {
                    if let Some(w) = sn.plan.walls.get(wi) {
                        let wdx = (w.b[0] - w.a[0]).abs();
                        let wdy = (w.b[1] - w.a[1]).abs();
                        if wdx >= wdy {
                            [0.0, if o.at[1] >= scy { 1.0 } else { -1.0 }]
                        } else {
                            [if o.at[0] >= scx { 1.0 } else { -1.0 }, 0.0]
                        }
                    } else {
                        [o.at[0] - scx, o.at[1] - scy]
                    }
                } else {
                    [o.at[0] - scx, o.at[1] - scy]
                };
                let ori = outward_orientation(out_vec, sn.plan.north_angle_deg);
                RegisteredOpening {
                    ref_id: format!("{}:opening:{}", sn.story_id, i + 1),
                    kind: o.kind,
                    door_subtype: o.door_subtype,
                    sash_code: o.sash_code.clone(),
                    is_entrance_door: o.is_entrance_door,
                    orientation: ori,
                    owner_room_ref,
                    at: [o.at[0] + dx, o.at[1] + dy],
                    width: o.width,
                    exterior: o.exterior,
                    walls: o.walls.clone(),
                }
            })
            .collect();

        let open_boundaries: Vec<RegisteredOpenBoundary> = sn
            .plan
            .open_boundaries
            .iter()
            .map(|ob| RegisteredOpenBoundary {
                room_a_ref: format!("{}:room:{}", sn.story_id, ob.room_a + 1),
                room_b_ref: format!("{}:room:{}", sn.story_id, ob.room_b + 1),
                width_mm: r0(ob.width_mm),
                at: [ob.at[0] + dx, ob.at[1] + dy],
                transom_drop_mm: r0(ob.transom_drop_mm),
            })
            .collect();

        let chases: Vec<RegisteredChase> = sn
            .plan
            .chases
            .iter()
            .map(|ch| RegisteredChase {
                ref_id: format!("{}:{}", sn.story_id, ch.ref_id),
                kind: ch.kind,
                at: [ch.at[0] + dx, ch.at[1] + dy],
                bbox: shift_box(ch.bbox, dx, dy),
                width_mm: ch.width_mm,
                depth_mm: ch.depth_mm,
                stud_count: ch.stud_count,
                pipe_deduction_m2: ch.pipe_deduction_m2,
                net_area_m2: ch.net_area_m2,
                pass_008: ch.pass_008,
                touches_exterior: ch.touches_exterior,
                room_ref: ch.room_idx.map(|ri| format!("{}:room:{}", sn.story_id, ri + 1)),
                hidden_zone_kind: ch.hidden_zone_kind,
                straight_vertical: false,
                loss_factor: 0.5,
            })
            .collect();

        let columns: Vec<RegisteredColumn> = sn
            .plan
            .columns
            .iter()
            .map(|c| RegisteredColumn {
                at: [c.at[0] + dx, c.at[1] + dy],
                width_mm: r0(c.width_mm),
                depth_mm: r0(c.depth_mm),
                is_through: c.is_through,
            })
            .collect();

        let stairs: Vec<RegisteredStair> = sn
            .plan
            .stairs
            .iter()
            .map(|st| RegisteredStair {
                steps: st.steps,
                pitch_mm: r0(st.pitch),
                width_mm: r0(st.width),
                bbox: shift_box(st.bbox, dx, dy),
            })
            .collect();

        let sill_mm = sec_summary.sill_height_mm.unwrap_or(145.0);
        let wall_height_m = match sn.story_id.as_str() {
            "1F" => {
                if has_upper_floor {
                    r3(((z_2f - z_1f).max(ceiling_height_mm + 200.0) + sill_mm) / 1000.0)
                } else {
                    r3((ceiling_height_mm + sill_mm) / 1000.0)
                }
            }
            "2F" => {
                if let Some(ev) = sec_summary.eave_level_mm.filter(|&e| e > z_2f + 1800.0 && e <= z_2f + 4500.0) {
                    r3((ev - z_2f) / 1000.0)
                } else {
                    r3(ceiling_height_mm / 1000.0)
                }
            }
            _ => r3(ceiling_height_mm / 1000.0),
        };

        if sn.story_kind == "foundation" && foundation.is_none() {
            let mut fa = analyze_foundation(
                &sn.model.flat,
                sn.view,
                &sn.model.roles[sn.view_idx],
                &sn.plan,
            );
            fa.shift(dx, dy);
            foundation = Some(fa);
        }

        let rooms: Vec<RegisteredRoom> = sn
            .plan
            .rooms
            .iter()
            .enumerate()
            .map(|(i, r)| {
                let poly: Vec<P> = r.polygon.iter().map(|q| [q[0] + dx, q[1] + dy]).collect();
                let bbox = shift_box(r.bbox, dx, dy);
                let mut names = r.names.clone();
                if sn.story_kind == "floor" && names.len() > 1 {
                    let arch_only: Vec<String> = names
                        .iter()
                        .filter(|nm| !is_crawlspace_label(nm))
                        .cloned()
                        .collect();
                    if !arch_only.is_empty() {
                        names = arch_only;
                    }
                }
                RegisteredRoom {
                    ref_id: format!("{}:room:{}", sn.story_id, i + 1),
                    names,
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
            wall_height_m,
            ceiling_height_mm,
            ch_source,
            north_angle_deg: sn.plan.north_angle_deg,
            registration: reg,
            module_grid: sn.plan.module_grid.clone(),
            axes_x,
            axes_y,
            walls,
            openings,
            open_boundaries,
            chases,
            columns,
            stairs,
            rooms,
            stair_boxes,
            floor_area_m2,
            bbox,
        });
    }

    // Clip embedded/off-building foundation walls & zones strictly to the 1F conditioned envelope
    if let Some(f1_story) = stories
        .iter()
        .find(|s| s.story_id == "1F")
        .or_else(|| stories.iter().find(|s| s.story_kind == "floor"))
    {
        let f1_room_box = super::prim::bbox(
            f1_story
                .rooms
                .iter()
                .filter(|r| r.zone_kind != "exterior")
                .flat_map(|r| [[r.bbox[0], r.bbox[1]], [r.bbox[2], r.bbox[3]]]),
        );
        let f1_env_raw = f1_room_box.or_else(|| {
            super::prim::bbox(f1_story.walls.iter().flat_map(|w| [w.a, w.b]))
        });
        if let Some(rb) = f1_env_raw {
            let f1_env = [rb[0] - 350.0, rb[1] - 350.0, rb[2] + 350.0, rb[3] + 350.0];
            let f1_wall_clip = [rb[0] - 450.0, rb[1] - 450.0, rb[2] + 450.0, rb[3] + 450.0];
            let excl_1f_boxes: Vec<B> = f1_story
                .rooms
                .iter()
                .filter(|r| {
                    let j = r.names.join(" ");
                    let up = j.to_ascii_uppercase();
                    r.zone_kind == "exterior"
                        || r.zone_kind == "bath"
                        || ["玄関", "ポーチ", "土間", "浴室"].iter().any(|k| j.contains(k))
                        || ["SCL", "SIC", "UB"].iter().any(|k| up.contains(k))
                })
                .map(|r| r.bbox)
                .collect();
            let in_box = |bx: B, p: P| p[0] >= bx[0] && p[0] <= bx[2] && p[1] >= bx[1] && p[1] <= bx[3];

            if let Some(ref mut fnd) = foundation {
                fnd.footing_walls.retain(|fw| {
                    let mid = [(fw.a[0] + fw.b[0]) * 0.5, (fw.a[1] + fw.b[1]) * 0.5];
                    dist(fw.a, fw.b) >= 200.0
                        && in_box(f1_wall_clip, mid)
                        && in_box(f1_wall_clip, fw.a)
                        && in_box(f1_wall_clip, fw.b)
                });
                for z in &mut fnd.zones {
                    let zc = [(z.bbox[0] + z.bbox[2]) * 0.5, (z.bbox[1] + z.bbox[3]) * 0.5];
                    let outside_env = !in_box(f1_env, zc);
                    let z_area = ((z.bbox[2] - z.bbox[0]).max(0.0) * (z.bbox[3] - z.bbox[1]).max(0.0)).max(1.0);
                    let hits_excl = excl_1f_boxes.iter().any(|eb| {
                        let iw = (z.bbox[2].min(eb[2]) - z.bbox[0].max(eb[0])).max(0.0);
                        let ih = (z.bbox[3].min(eb[3]) - z.bbox[1].max(eb[1])).max(0.0);
                        (iw * ih) / z_area >= 0.45
                    });
                    if outside_env || hits_excl {
                        z.role = "entrance_excluded";
                    }
                }
            }
            if let Some(fnd_idx) = stories.iter().position(|s| s.story_kind == "foundation") {
                stories[fnd_idx].walls.retain(|w| {
                    let mid = [(w.a[0] + w.b[0]) * 0.5, (w.a[1] + w.b[1]) * 0.5];
                    dist(w.a, w.b) >= 200.0
                        && in_box(f1_wall_clip, mid)
                        && in_box(f1_wall_clip, w.a)
                        && in_box(f1_wall_clip, w.b)
                });
                stories[fnd_idx].rooms.retain(|r| {
                    let rc = [(r.bbox[0] + r.bbox[2]) * 0.5, (r.bbox[1] + r.bbox[3]) * 0.5];
                    in_box(f1_wall_clip, rc)
                });
            }
        }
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

    // Match 1F chases against 2F floor rooms/chases to classify straight vertical (r=0.7) vs offset (r=0.5)
    let r2f_bboxes: Vec<B> = stories
        .iter()
        .find(|s| s.story_id == "2F")
        .map(|s2| {
            s2.rooms
                .iter()
                .filter(|r| r.zone_kind == "habitable")
                .map(|r| r.bbox)
                .collect()
        })
        .unwrap_or_default();
    let r2f_chases: Vec<P> = stories
        .iter()
        .find(|s| s.story_id == "2F")
        .map(|s2| s2.chases.iter().map(|c| c.at).collect())
        .unwrap_or_default();
    for st in &mut stories {
        for ch in &mut st.chases {
            let aligned = r2f_chases.iter().any(|&p| dist(p, ch.at) <= 450.0)
                || r2f_bboxes.iter().any(|&b| super::prim::inside(b, ch.at));
            ch.straight_vertical = aligned;
            ch.loss_factor = if aligned { 0.7 } else { 0.5 };
        }
    }

    // Compute crawlspace zone overlap with 1F rooms
    if let (Some(fa), Some(s1)) = (&mut foundation, stories.iter().find(|s| s.story_id == "1F")) {
        for z in &mut fa.zones {
            let mut ovs: Vec<(String, f64)> = Vec::new();
            for r in &s1.rooms {
                if r.zone_kind == "exterior" {
                    continue;
                }
                let a = bbox_overlap_area_m2(z.bbox, r.bbox);
                if a >= 0.25 {
                    ovs.push((r.ref_id.clone(), r2(a)));
                }
            }
            z.overlap_1f_rooms = ovs;
        }
    }

    // Exterior walls & openings by 8 orientations rotated by North arrow (true story wall height)
    let mut by_orientation: BTreeMap<&'static str, OrientationWallStats> = BTreeMap::new();
    for dir in ["N", "NE", "E", "SE", "S", "SW", "W", "NW"] {
        by_orientation.insert(dir, OrientationWallStats::default());
    }
    let mut entrance_door_area_m2 = 0.0f64;
    let mut entrance_door_orientation: &'static str = "E";

    for &si in &floor_indices {
        let st = &stories[si];
        let wall_h_m = st.wall_height_m;
        let sb = st.bbox;
        let scx = (sb[0] + sb[2]) / 2.0;
        let scy = (sb[1] + sb[3]) / 2.0;
        let rbox = indoor_rooms_bbox_reg(&st.rooms);
        let mut wall_dir: Vec<&'static str> = vec!["N"; st.walls.len()];
        let mut segs_by_ori: BTreeMap<&'static str, Vec<(f64, f64, f64)>> = BTreeMap::new();
        for dir in ["N", "NE", "E", "SE", "S", "SW", "W", "NW"] {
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
            let out_vec = if dx >= dy {
                [0.0, if mid[1] >= scy { 1.0 } else { -1.0 }]
            } else {
                [if mid[0] >= scx { 1.0 } else { -1.0 }, 0.0]
            };
            let ori = outward_orientation(out_vec, st.north_angle_deg);
            wall_dir[wi] = ori;
            if rbox.is_some_and(|rb| !wall_near_box(w.a, w.b, rb, 1200.0)) {
                continue;
            }
            let seg = if dx >= dy {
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
            e.gross_area_m2 += (merged_len / 1000.0) * wall_h_m;
        }

        for o in &st.openings {
            if !o.exterior {
                continue;
            }
            if rbox.is_some_and(|rb| !wall_near_box(o.at, o.at, rb, 900.0)) {
                continue;
            }
            let ori = o
                .walls
                .first()
                .and_then(|&wi| st.walls.get(wi).filter(|w| w.exterior).map(|_| wall_dir[wi]))
                .unwrap_or(o.orientation);
            let h_m = if o.is_entrance_door || o.kind == "door" { 2.2 } else { 1.2 };
            let area = (o.width / 1000.0) * h_m;
            if o.is_entrance_door {
                entrance_door_area_m2 += area;
                entrance_door_orientation = ori;
            }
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

    let roof_slope_factor = sec_summary
        .roof_pitch_rise_per_10
        .map(|rise| r3((1.0 + (rise / 10.0).powi(2)).sqrt()))
        .unwrap_or(1.0);
    let proj_roof_m2 = r2(lower_roof_m2 + upper_roof_m2);
    let lower_roof_sloped = r2(lower_roof_m2 * roof_slope_factor);
    let upper_roof_sloped = r2(upper_roof_m2 * roof_slope_factor);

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
        section_summary: sec_summary,
        foundation,
        stories,
        vertical_links,
        envelope: EnvelopeSummary {
            foundation_area_m2: r2(foundation_area_m2),
            lower_roof_area_m2: lower_roof_sloped,
            upper_roof_area_m2: upper_roof_sloped,
            projected_roof_area_m2: proj_roof_m2,
            roof_slope_factor,
            overhang_floor_area_m2: r2(overhang_floor_m2),
            total_roof_ceiling_area_m2: r2(lower_roof_sloped + upper_roof_sloped),
            total_conditioned_floor_area_m2: r2(total_conditioned_floor_area_m2),
            total_conditioned_volume_m3: r2(total_conditioned_volume_m3),
            entrance_door_area_m2: r2(entrance_door_area_m2),
            entrance_door_orientation,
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
                            .with("polygon", Value::Arr(r.polygon.iter().map(|q| pt(*q)).collect()))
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
                let openings_v: Vec<Value> = s
                    .openings
                    .iter()
                    .map(|o| {
                        Obj::new()
                            .with("ref", o.ref_id.as_str())
                            .with("kind", o.kind)
                            .with("doorSubtype", o.door_subtype)
                            .with("sashCode", o.sash_code.as_deref())
                            .with("isEntranceDoor", o.is_entrance_door)
                            .with("orientation", o.orientation)
                            .with("ownerRoomRef", o.owner_room_ref.as_deref())
                            .with("at", pt(o.at))
                            .with("width", r0(o.width))
                            .with("exterior", o.exterior)
                            .into()
                    })
                    .collect();
                let open_b_v: Vec<Value> = s
                    .open_boundaries
                    .iter()
                    .map(|ob| {
                        Obj::new()
                            .with("roomARef", ob.room_a_ref.as_str())
                            .with("roomBRef", ob.room_b_ref.as_str())
                            .with("widthMm", ob.width_mm)
                            .with("at", pt(ob.at))
                            .with("transomDropMm", ob.transom_drop_mm)
                            .into()
                    })
                    .collect();
                let chases_v: Vec<Value> = s
                    .chases
                    .iter()
                    .map(|c| {
                        Obj::new()
                            .with("ref", c.ref_id.as_str())
                            .with("kind", c.kind)
                            .with("at", pt(c.at))
                            .with("bbox", boxv(c.bbox))
                            .with("widthMm", c.width_mm)
                            .with("depthMm", c.depth_mm)
                            .with("studCount", c.stud_count)
                            .with("pipeDeductionM2", c.pipe_deduction_m2)
                            .with("netAreaM2", c.net_area_m2)
                            .with("pass008", c.pass_008)
                            .with("touchesExterior", c.touches_exterior)
                            .with("roomRef", c.room_ref.as_deref())
                            .with("hiddenZoneKind", c.hidden_zone_kind)
                            .with("straightVertical", c.straight_vertical)
                            .with("lossFactor", r2(c.loss_factor))
                            .into()
                    })
                    .collect();
                let columns_v: Vec<Value> = s
                    .columns
                    .iter()
                    .map(|c| {
                        Obj::new()
                            .with("at", pt(c.at))
                            .with("widthMm", r0(c.width_mm))
                            .with("depthMm", r0(c.depth_mm))
                            .with("isThrough", c.is_through)
                            .into()
                    })
                    .collect();
                let stairs_v: Vec<Value> = s
                    .stairs
                    .iter()
                    .map(|st| {
                        Obj::new()
                            .with("steps", st.steps)
                            .with("pitchMm", st.pitch_mm)
                            .with("widthMm", st.width_mm)
                            .with("bbox", boxv(st.bbox))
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
                    .with("wallHeightM", s.wall_height_m)
                    .with("ceilingHeightMm", r0(s.ceiling_height_mm))
                    .with("chSource", s.ch_source)
                    .with("northAngleDeg", s.north_angle_deg.map(r0))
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
                    .with("openings", openings_v)
                    .with("openBoundaries", open_b_v)
                    .with("chases", chases_v)
                    .with("columns", columns_v)
                    .with("stairs", stairs_v)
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
            .with("projectedRoofAreaM2", self.envelope.projected_roof_area_m2)
            .with("roofSlopeFactor", self.envelope.roof_slope_factor)
            .with("overhangFloorAreaM2", self.envelope.overhang_floor_area_m2)
            .with("totalRoofCeilingAreaM2", self.envelope.total_roof_ceiling_area_m2)
            .with("totalConditionedFloorAreaM2", self.envelope.total_conditioned_floor_area_m2)
            .with("totalConditionedVolumeM3", self.envelope.total_conditioned_volume_m3)
            .with("entranceDoorAreaM2", self.envelope.entrance_door_area_m2)
            .with("entranceDoorOrientation", self.envelope.entrance_door_orientation)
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

        let sec_v = Obj::new()
            .with("hasSectionView", self.section_summary.has_section_view)
            .with("sillHeightMm", self.section_summary.sill_height_mm)
            .with("interFloorMm", self.section_summary.inter_floor_mm)
            .with("eaveLevelMm", self.section_summary.eave_level_mm)
            .with("exhaustTowerM", self.section_summary.exhaust_tower_m)
            .with("eaveOverhangMm", self.section_summary.eave_overhang_mm)
            .with("roofPitchRisePer10", self.section_summary.roof_pitch_rise_per_10);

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
            .with("sectionSummary", sec_v)
            .with("foundation", self.foundation.as_ref().map(|f| f.to_json()).unwrap_or(Value::Null))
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
