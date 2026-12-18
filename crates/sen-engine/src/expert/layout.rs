//! Sheet Composition, Exterior Margin Callout Columns, Multi-Head Branched Leader Trees,
//! Optional Builder Legend Tables (`凡例`), and Crossing-Repair Router.

use super::anchor::PlacedItem;
use super::grid::{
    boxes_overlap, segments_cross, InkOccupancyGrid, INK_DRAFTED_SYMBOL, INK_DRAFTED_TEXT,
    INK_LEADER, INK_TEXT,
};
use super::intent::{EquipKind, GrammarRules, LayerTargets};
use super::symbols::{emit_symbol_ops, line_op, sanitize_cp932, solid_arrowhead_ops, text_op};
use crate::engine::ops::text_length;
use sen_core::json::{Obj, Value};
use std::collections::{BTreeMap, HashMap};

#[derive(Clone, Copy, Debug, PartialEq, Eq, PartialOrd, Ord)]
pub enum MarginSide {
    Right,
    Left,
    Top,
    Bottom,
}

impl MarginSide {
    pub fn as_str(self) -> &'static str {
        match self {
            Self::Right => "right",
            Self::Left => "left",
            Self::Top => "top",
            Self::Bottom => "bottom",
        }
    }
}

#[derive(Clone, Debug)]
pub struct CalloutGroup {
    pub id: usize,
    pub kind: EquipKind,
    pub spec: String,
    pub note: Option<String>,
    pub side: MarginSide,
    pub anchors: Vec<[f64; 2]>,
    pub text_origin: [f64; 2],
    pub landing_pt: [f64; 2],
    pub shelf_end: [f64; 2],
    pub box_bbox: [f64; 4],
    pub note_origin: Option<[f64; 2]>,
}

fn measure_callout_box(spec: &str, note: Option<&str>, grammar: &GrammarRules, scale: f64) -> (f64, f64) {
    let sp_w = text_length(&sanitize_cp932(spec), grammar.primary_height_mm, 0.0) * scale;
    let nt_w = note
        .map(|n| {
            grammar.subnote_indent_paper_mm * scale
                + text_length(&sanitize_cp932(n), grammar.subnote_height_mm, 0.0) * scale
        })
        .unwrap_or(0.0);
    let total_w = sp_w.max(nt_w).max(600.0) + 120.0;
    let total_h = grammar.primary_height_mm * scale
        + if note.is_some() {
            grammar.subnote_height_mm * scale * 2.2
        } else {
            scale * 1.8
        };
    (total_w, total_h)
}

fn measure_side_congestion(grid: &InkOccupancyGrid, side: MarginSide, offset_mm: f64, scale: f64) -> usize {
    let pb = grid.plan_box;
    let band = (28.0 * scale).max(1600.0);
    let region = match side {
        MarginSide::Right => [pb[2] + offset_mm, pb[1], pb[2] + offset_mm + band, pb[3]],
        MarginSide::Left => [pb[0] - offset_mm - band, pb[1], pb[0] - offset_mm, pb[3]],
        MarginSide::Top => [pb[0], pb[3] + offset_mm, pb[2], pb[3] + offset_mm + band],
        MarginSide::Bottom => [pb[0], pb[1] - offset_mm - band, pb[2], pb[1] - offset_mm],
    };
    grid.count_mask(region, INK_TEXT)
}

fn nearest_side_for_point(pt: [f64; 2], grid: &InkOccupancyGrid, offset_mm: f64, scale: f64) -> MarginSide {
    let pb = grid.plan_box;
    let scores = [
        (MarginSide::Right, (pb[2] - pt[0]).max(0.0) + measure_side_congestion(grid, MarginSide::Right, offset_mm, scale) as f64 * 120.0 - 200.0),
        (MarginSide::Left, (pt[0] - pb[0]).max(0.0) + measure_side_congestion(grid, MarginSide::Left, offset_mm, scale) as f64 * 120.0),
        (MarginSide::Top, (pb[3] - pt[1]).max(0.0) + measure_side_congestion(grid, MarginSide::Top, offset_mm, scale) as f64 * 120.0),
        (MarginSide::Bottom, (pt[1] - pb[1]).max(0.0) + measure_side_congestion(grid, MarginSide::Bottom, offset_mm, scale) as f64 * 120.0),
    ];
    scores
        .into_iter()
        .min_by(|a, b| a.1.total_cmp(&b.1))
        .map(|(s, _)| s)
        .unwrap_or(MarginSide::Right)
}

fn pick_side_for_anchors(
    anchors: &[[f64; 2]],
    grid: &InkOccupancyGrid,
    offset_mm: f64,
    scale: f64,
    flip_sides: bool,
) -> MarginSide {
    let pb = grid.plan_box;
    let n = anchors.len().max(1) as f64;
    let mean_x = anchors.iter().map(|a| a[0]).sum::<f64>() / n;
    let mean_y = anchors.iter().map(|a| a[1]).sum::<f64>() / n;
    let x_span = anchors.iter().map(|a| a[0]).fold(f64::NEG_INFINITY, f64::max)
        - anchors.iter().map(|a| a[0]).fold(f64::INFINITY, f64::min);
    let y_span = anchors.iter().map(|a| a[1]).fold(f64::NEG_INFINITY, f64::max)
        - anchors.iter().map(|a| a[1]).fold(f64::INFINITY, f64::min);

    let d_right = (pb[2] - mean_x).max(0.0);
    let d_left = (mean_x - pb[0]).max(0.0);
    let d_top = (pb[3] - mean_y).max(0.0);
    let d_bot = (mean_y - pb[1]).max(0.0);

    let horiz_bonus = if anchors.len() >= 2 && x_span > y_span * 1.3 { -400.0 } else { 0.0 };
    let vert_bonus = if anchors.len() >= 2 && y_span > x_span * 1.3 { -400.0 } else { 0.0 };

    let mut scores = [
        (
            MarginSide::Right,
            d_right + measure_side_congestion(grid, MarginSide::Right, offset_mm, scale) as f64 * 150.0
                - 250.0
                + vert_bonus
                + if flip_sides { 500.0 } else { 0.0 },
        ),
        (
            MarginSide::Left,
            d_left + measure_side_congestion(grid, MarginSide::Left, offset_mm, scale) as f64 * 150.0
                + vert_bonus
                + if flip_sides { -300.0 } else { 0.0 },
        ),
        (
            MarginSide::Top,
            d_top + measure_side_congestion(grid, MarginSide::Top, offset_mm, scale) as f64 * 150.0 + horiz_bonus,
        ),
        (
            MarginSide::Bottom,
            d_bot + measure_side_congestion(grid, MarginSide::Bottom, offset_mm, scale) as f64 * 150.0 + horiz_bonus,
        ),
    ];
    scores.sort_by(|a, b| a.1.total_cmp(&b.1));
    scores[0].0
}

fn candidate_routes(
    anchor: [f64; 2],
    landing: [f64; 2],
    side: MarginSide,
    plan_box: [f64; 4],
) -> Vec<Vec<[f64; 2]>> {
    let mut routes = Vec::new();
    let dx = landing[0] - anchor[0];
    let dy = landing[1] - anchor[1];
    match side {
        MarginSide::Right | MarginSide::Left => {
            if dy.abs() < 30.0 {
                routes.push(vec![anchor, landing]);
            }
            let dir_x = if dx >= 0.0 { 1.0 } else { -1.0 };
            let dir_y = if dy >= 0.0 { 1.0 } else { -1.0 };

            // 1. Classic BAQOOL 45-deg -> Horizontal
            let diag_x = anchor[0] + dir_x * dy.abs();
            if (dir_x > 0.0 && diag_x <= landing[0] - 40.0) || (dir_x < 0.0 && diag_x >= landing[0] + 40.0) {
                routes.push(vec![anchor, [diag_x, landing[1]], landing]);
            }

            // 2. Vertical -> Horizontal
            routes.push(vec![anchor, [anchor[0], landing[1]], landing]);

            // 3. Channel tracks near landing column
            for &track in &[120.0_f64, 260.0, 420.0, 600.0, 800.0, 1020.0, 1260.0] {
                if dx.abs() > track + 60.0 {
                    let kx = landing[0] - dir_x * track;
                    routes.push(vec![anchor, [kx, anchor[1]], [kx, landing[1]], landing]);
                }
            }

            // 4. Short horizontal stub -> 45-deg -> Horizontal
            for &stub in &[180.0_f64, 420.0, 720.0] {
                if dx.abs() > stub + 40.0 {
                    let stub_x = anchor[0] + dir_x * stub;
                    let rem_dx = (landing[0] - stub_x).abs();
                    let reach_y = dir_y * dy.abs().min(rem_dx);
                    let diag_pt = [stub_x + dir_x * reach_y.abs(), anchor[1] + reach_y];
                    if (diag_pt[1] - landing[1]).abs() < 15.0 {
                        routes.push(vec![anchor, [stub_x, anchor[1]], diag_pt, landing]);
                    } else {
                        routes.push(vec![anchor, [stub_x, anchor[1]], [stub_x, landing[1]], landing]);
                    }
                }
            }

            // 5. Escape dogleg vertically first
            for &vy in &[220.0_f64, -220.0, 480.0, -480.0, 800.0, -800.0] {
                let my = anchor[1] + vy;
                for &track in &[160.0_f64, 480.0, 840.0] {
                    if dx.abs() > track + 60.0 {
                        let kx = landing[0] - dir_x * track;
                        routes.push(vec![anchor, [anchor[0], my], [kx, my], [kx, landing[1]], landing]);
                    }
                }
            }

            // 6. Perimeter bypass above or below plan_box
            for &by in &[plan_box[3] + 240.0, plan_box[1] - 240.0] {
                for &track in &[140.0_f64, 340.0] {
                    let kx = landing[0] - dir_x * track;
                    routes.push(vec![anchor, [anchor[0], by], [kx, by], [kx, landing[1]], landing]);
                }
            }
        }
        MarginSide::Top | MarginSide::Bottom => {
            if dx.abs() < 30.0 {
                routes.push(vec![anchor, landing]);
            }
            let dir_y = if dy >= 0.0 { 1.0 } else { -1.0 };
            let diag_y = anchor[1] + dir_y * dx.abs();
            if (dir_y > 0.0 && diag_y <= landing[1] - 40.0) || (dir_y < 0.0 && diag_y >= landing[1] + 40.0) {
                routes.push(vec![anchor, [landing[0], diag_y], landing]);
            }
            routes.push(vec![anchor, [anchor[0], landing[1]], landing]);
            routes.push(vec![anchor, [landing[0], anchor[1]], landing]);
            for &track in &[140.0_f64, 340.0, 560.0, 820.0, 1100.0] {
                if dy.abs() > track + 60.0 {
                    let ky = landing[1] - dir_y * track;
                    routes.push(vec![anchor, [anchor[0], ky], [landing[0], ky], landing]);
                }
            }
            // Perimeter bypass left or right of plan_box
            for &bx in &[plan_box[0] - 240.0, plan_box[2] + 240.0] {
                for &track in &[160.0_f64, 360.0] {
                    let ky = landing[1] - dir_y * track;
                    routes.push(vec![anchor, [bx, anchor[1]], [bx, ky], [landing[0], ky], landing]);
                }
            }
        }
    }
    if routes.is_empty() {
        routes.push(vec![anchor, landing]);
    }
    routes
}

fn route_is_ortho45(pts: &[[f64; 2]]) -> bool {
    pts.windows(2).all(|w| {
        let dx = (w[1][0] - w[0][0]).abs();
        let dy = (w[1][1] - w[0][1]).abs();
        if dx.hypot(dy) < 1.0 {
            return true;
        }
        let deg = dy.atan2(dx).to_degrees();
        deg <= 2.5 || deg >= 87.5 || (deg - 45.0).abs() <= 2.5
    })
}

fn score_route(pts: &[[f64; 2]], grid: &InkOccupancyGrid, group_id: usize) -> f64 {
    let mut score = if route_is_ortho45(pts) { 100.0 } else { -1500.0 };
    let mut len_tot = 0.0;
    for w in pts.windows(2) {
        let a = w[0];
        let b = w[1];
        len_tot += (b[0] - a[0]).hypot(b[1] - a[1]);
        score -= grid.leader_crossings(a, b, group_id) as f64 * 12_000.0;
        score -= grid.count_line_mask(a, b, INK_TEXT | INK_DRAFTED_TEXT) as f64 * 4_000.0;
    }
    score - len_tot * 0.01
}

#[derive(Clone, Copy, Debug)]
pub struct LayoutOpts {
    pub scale: f64,
    pub margin_offset_paper_mm: f64,
    pub include_legend: bool,
    pub flip_sides: bool,
}

#[derive(Clone)]
struct PendingGroup {
    id: usize,
    kind: EquipKind,
    spec: String,
    note: Option<String>,
    anchors: Vec<[f64; 2]>,
}

#[derive(Clone, Debug)]
pub struct LayoutOutput {
    pub ops: Vec<Value>,
    pub groups: Vec<CalloutGroup>,
    pub drafted_text_boxes: Vec<[f64; 4]>,
    pub leader_segments: Vec<([f64; 2], [f64; 2], usize)>,
}

fn build_pending_groups(
    placed: &[PlacedItem],
    grid: &InkOccupancyGrid,
    offset_mm: f64,
    scale: f64,
) -> Vec<PendingGroup> {
    let mut grouped_map: BTreeMap<(u8, String, String), Vec<[f64; 2]>> = BTreeMap::new();
    let mut kind_for_key: BTreeMap<(u8, String, String), EquipKind> = BTreeMap::new();
    for item in placed {
        if item.kind == EquipKind::AirflowArrow {
            continue;
        }
        let Some(sp) = &item.spec else { continue };
        let nt = item.note.clone().unwrap_or_default();
        let key = (item.kind as u8, sp.clone(), nt);
        grouped_map.entry(key.clone()).or_default().push(item.center);
        kind_for_key.insert(key, item.kind);
    }

    let mut out = Vec::new();
    let mut gid = 0usize;
    for (key, anchors) in grouped_map {
        let kind = kind_for_key[&key];
        let spec = key.1;
        let note = if key.2.is_empty() { None } else { Some(key.2) };
        if anchors.len() > 3 {
            // Partition large full-house equipment groups by nearest clean perimeter side
            let mut by_side: BTreeMap<MarginSide, Vec<[f64; 2]>> = BTreeMap::new();
            for &pt in &anchors {
                let s = nearest_side_for_point(pt, grid, offset_mm, scale);
                by_side.entry(s).or_default().push(pt);
            }
            for (_s, sub_anchors) in by_side {
                out.push(PendingGroup {
                    id: gid,
                    kind,
                    spec: spec.clone(),
                    note: note.clone(),
                    anchors: sub_anchors,
                });
                gid += 1;
            }
        } else {
            out.push(PendingGroup {
                id: gid,
                kind,
                spec,
                note,
                anchors,
            });
            gid += 1;
        }
    }
    out
}

fn layout_once(
    placed: &[PlacedItem],
    pending: &[PendingGroup],
    grid: &mut InkOccupancyGrid,
    layers: &LayerTargets,
    grammar: &GrammarRules,
    opts: LayoutOpts,
    side_overrides: &HashMap<usize, MarginSide>,
) -> (LayoutOutput, Vec<(usize, usize)>) {
    let scale = opts.scale;
    let margin_offset_paper_mm = opts.margin_offset_paper_mm;
    let include_legend = opts.include_legend;
    let flip_sides = opts.flip_sides;
    grid.clear_drafted();
    for item in placed {
        grid.mark_box(item.bbox, INK_DRAFTED_SYMBOL);
    }

    let mut ops: Vec<Value> = Vec::new();
    for item in placed {
        emit_symbol_ops(item, layers, grammar, scale, &mut ops);
        if item.kind == EquipKind::AirflowArrow {
            if let Some(m3h) = item.flow_m3h {
                let tag = format!("{m3h:.0}m3/h");
                let tw = text_length(&tag, grammar.tag_height_mm, 0.0) * scale;
                let th = grammar.tag_height_mm * scale;
                let at = [item.center[0] - tw * 0.5, item.center[1] + scale * 1.4];
                let tbb = [at[0], at[1], at[0] + tw, at[1] + th];
                if !grid.overlaps_base_text(tbb) && !grid.overlaps_drafted_text(tbb) {
                    ops.push(text_op(&layers.annotation_layer, at, &tag, grammar.tag_height_mm, 3));
                    grid.drafted_text_boxes.push(tbb);
                    grid.mark_box(tbb, INK_DRAFTED_TEXT);
                }
            }
        }
    }

    let offset_mm = margin_offset_paper_mm * scale;
    let pb = grid.plan_box;
    let mut side_buckets: BTreeMap<MarginSide, Vec<PendingGroup>> = BTreeMap::new();

    for pg in pending {
        let side = side_overrides
            .get(&pg.id)
            .copied()
            .unwrap_or_else(|| pick_side_for_anchors(&pg.anchors, grid, offset_mm, scale, flip_sides));
        side_buckets.entry(side).or_default().push(pg.clone());
    }

    let mut groups: Vec<CalloutGroup> = Vec::new();
    let min_pitch_mm = (grammar.line_pitch_paper_mm * scale).max(scale * 7.2);

    for (side, mut list) in side_buckets {
        match side {
            MarginSide::Right | MarginSide::Left => {
                list.sort_by(|a, b| {
                    let ay = a.anchors.iter().map(|p| p[1]).sum::<f64>() / a.anchors.len().max(1) as f64;
                    let by = b.anchors.iter().map(|p| p[1]).sum::<f64>() / b.anchors.len().max(1) as f64;
                    by.total_cmp(&ay)
                });
                let max_w = list
                    .iter()
                    .map(|g| measure_callout_box(&g.spec, g.note.as_deref(), grammar, scale).0)
                    .fold(0.0, f64::max);

                let mut best_x_col = if side == MarginSide::Right {
                    pb[2] + offset_mm
                } else {
                    pb[0] - offset_mm - max_w
                };
                for step in 0..=4 {
                    let extra = step as f64 * (14.0 * scale);
                    let cand_x = if side == MarginSide::Right {
                        pb[2] + offset_mm + extra
                    } else {
                        pb[0] - offset_mm - max_w - extra
                    };
                    let col_bb = [cand_x, pb[1] - 400.0, cand_x + max_w, pb[3] + 400.0];
                    if !grid.overlaps_base_text(col_bb) && grid.count_mask(col_bb, INK_TEXT) == 0 {
                        best_x_col = cand_x;
                        break;
                    }
                }

                let mut prev_bot = pb[3] + 2400.0;
                for PendingGroup { id: gid, kind, spec, note, anchors } in list {
                    let (bw, bh) = measure_callout_box(&spec, note.as_deref(), grammar, scale);
                    let mean_y = anchors.iter().map(|a| a[1]).sum::<f64>() / anchors.len().max(1) as f64;
                    let mut y_top = (mean_y + bh * 0.5).min(prev_bot - min_pitch_mm * 0.45);
                    let sp_h = grammar.primary_height_mm * scale;

                    for attempt in 0..30 {
                        let cand_top = y_top - (attempt as f64) * (min_pitch_mm * 0.65);
                        let bb = [best_x_col, cand_top - bh, best_x_col + bw, cand_top];
                        if !grid.overlaps_base_text(bb) && !grid.overlaps_drafted_text(bb) {
                            y_top = cand_top;
                            break;
                        }
                    }

                    let bb = [best_x_col, y_top - bh, best_x_col + bw, y_top];
                    prev_bot = bb[1];
                    let text_origin = [best_x_col + 40.0, y_top - sp_h - 15.0];
                    let shelf_y = text_origin[1] - scale * 0.7;
                    let (landing_pt, shelf_end) = if side == MarginSide::Right {
                        ([best_x_col, shelf_y], [best_x_col + bw - 40.0, shelf_y])
                    } else {
                        ([best_x_col + bw, shelf_y], [best_x_col + 40.0, shelf_y])
                    };
                    let note_origin = note.as_ref().map(|_| {
                        [
                            text_origin[0] + grammar.subnote_indent_paper_mm * scale * 0.5,
                            shelf_y - grammar.subnote_height_mm * scale * 1.4,
                        ]
                    });

                    grid.drafted_text_boxes.push(bb);
                    grid.mark_box(bb, INK_DRAFTED_TEXT);

                    groups.push(CalloutGroup {
                        id: gid,
                        kind,
                        spec,
                        note,
                        side,
                        anchors,
                        text_origin,
                        landing_pt,
                        shelf_end,
                        box_bbox: bb,
                        note_origin,
                    });
                }
            }
            MarginSide::Top | MarginSide::Bottom => {
                list.sort_by(|a, b| {
                    let ax = a.anchors.iter().map(|p| p[0]).sum::<f64>() / a.anchors.len().max(1) as f64;
                    let bx = b.anchors.iter().map(|p| p[0]).sum::<f64>() / b.anchors.len().max(1) as f64;
                    ax.total_cmp(&bx)
                });
                let max_h = list
                    .iter()
                    .map(|g| measure_callout_box(&g.spec, g.note.as_deref(), grammar, scale).1)
                    .fold(0.0, f64::max);

                let mut best_y_edge = if side == MarginSide::Top {
                    pb[3] + offset_mm
                } else {
                    pb[1] - offset_mm - max_h
                };
                for y_step in 0..=4 {
                    let extra = y_step as f64 * (14.0 * scale);
                    let cand_y = if side == MarginSide::Top {
                        pb[3] + offset_mm + extra
                    } else {
                        pb[1] - offset_mm - max_h - extra
                    };
                    let row_bb = [pb[0] - 400.0, cand_y, pb[2] + 400.0, cand_y + max_h];
                    if !grid.overlaps_base_text(row_bb) && grid.count_mask(row_bb, INK_TEXT) == 0 {
                        best_y_edge = cand_y;
                        break;
                    }
                }

                let mut cursor_x = pb[0] - 200.0;
                for PendingGroup { id: gid, kind, spec, note, anchors } in list {
                    let (bw, bh) = measure_callout_box(&spec, note.as_deref(), grammar, scale);
                    let mean_x = anchors.iter().map(|a| a[0]).sum::<f64>() / anchors.len().max(1) as f64;
                    let mut cx = (mean_x - bw * 0.5).max(cursor_x + 220.0);
                    let y0 = best_y_edge;
                    for attempt in 0..24 {
                        let tx = cx + (attempt as f64) * 350.0;
                        let bb = [tx, y0, tx + bw, y0 + bh];
                        if !grid.overlaps_base_text(bb) && !grid.overlaps_drafted_text(bb) {
                            cx = tx;
                            break;
                        }
                    }
                    let bb = [cx, y0, cx + bw, y0 + bh];
                    cursor_x = bb[2];
                    let sp_h = grammar.primary_height_mm * scale;
                    let text_origin = [cx + 40.0, bb[3] - sp_h - 15.0];
                    let shelf_y = text_origin[1] - scale * 0.7;
                    let landing_pt = [cx, shelf_y];
                    let shelf_end = [cx + bw - 40.0, shelf_y];
                    let note_origin = note.as_ref().map(|_| {
                        [
                            text_origin[0] + grammar.subnote_indent_paper_mm * scale * 0.5,
                            shelf_y - grammar.subnote_height_mm * scale * 1.4,
                        ]
                    });
                    grid.drafted_text_boxes.push(bb);
                    grid.mark_box(bb, INK_DRAFTED_TEXT);
                    groups.push(CalloutGroup {
                        id: gid,
                        kind,
                        spec,
                        note,
                        side,
                        anchors,
                        text_origin,
                        landing_pt,
                        shelf_end,
                        box_bbox: bb,
                        note_origin,
                    });
                }
            }
        }
    }

    // Emit callout texts + BAQOOL landing shelf lines + zero-crossing multi-head leaders
    let ly_ann = layers.annotation_layer.as_str();
    let ly_vent = layers.vent_layer.as_str();
    for grp in &groups {
        ops.push(text_op(ly_ann, grp.text_origin, &grp.spec, grammar.primary_height_mm, grammar.text_color));
        ops.push(line_op(ly_ann, grp.landing_pt, grp.shelf_end, grammar.text_color, 1));
        if let (Some(nt), Some(np)) = (&grp.note, grp.note_origin) {
            ops.push(text_op(ly_ann, np, nt, grammar.subnote_height_mm, grammar.text_color));
        }

        for &anchor in &grp.anchors {
            let candidates = candidate_routes(anchor, grp.landing_pt, grp.side, pb);
            let mut best_pts = candidates[0].clone();
            let mut best_sc = f64::NEG_INFINITY;
            for pts in candidates {
                let sc = score_route(&pts, grid, grp.id);
                if sc > best_sc {
                    best_sc = sc;
                    best_pts = pts;
                }
            }
            for w in best_pts.windows(2) {
                let a = w[0];
                let b = w[1];
                if (b[0] - a[0]).hypot(b[1] - a[1]) >= 2.0 {
                    ops.push(line_op(ly_ann, a, b, grammar.text_color, 1));
                    grid.leader_segments.push((a, b, grp.id));
                    grid.mark_line(a, b, 25.0, INK_LEADER);
                }
            }
            if best_pts.len() >= 2 {
                let tip = best_pts[0];
                let prev = best_pts[1];
                let dir_into_tip = [tip[0] - prev[0], tip[1] - prev[1]];
                ops.push(solid_arrowhead_ops(
                    ly_vent,
                    tip,
                    dir_into_tip,
                    (scale * 2.2).clamp(80.0, 180.0),
                    (scale * 0.75).clamp(28.0, 65.0),
                    grammar.text_color,
                ));
            }
        }
    }

    // Optional BAQOOL Builder Legend Table (`凡例`) placed cleanly in unoccupied perimeter corner
    if include_legend && !groups.is_empty() {
        let row_h = (grammar.line_pitch_paper_mm * scale).max(scale * 7.5);
        let legend_w = (groups
            .iter()
            .map(|g| text_length(&sanitize_cp932(&g.spec), grammar.subnote_height_mm, 0.0) * scale)
            .fold(1400.0, f64::max)
            + 700.0)
            .max(2000.0);
        let legend_h = row_h * (groups.len() as f64 + 1.3);

        let mut lx = pb[2] + offset_mm;
        let mut ly_top = pb[1] + legend_h;
        'outer: for xs in [pb[2] + offset_mm, pb[2] + offset_mm + legend_w * 0.4, pb[0] - offset_mm - legend_w] {
            for ys_step in 0..10 {
                let yt = pb[1] + legend_h - (ys_step as f64) * 550.0;
                let lbb = [xs, yt - legend_h, xs + legend_w, yt];
                if !grid.overlaps_base_text(lbb)
                    && !grid.overlaps_drafted_text(lbb)
                    && !boxes_overlap(lbb, pb)
                {
                    lx = xs;
                    ly_top = yt;
                    break 'outer;
                }
            }
        }

        let lbb = [lx, ly_top - legend_h, lx + legend_w, ly_top];
        if !grid.overlaps_base_text(lbb) && !grid.overlaps_drafted_text(lbb) && !boxes_overlap(lbb, pb) {
            grid.drafted_text_boxes.push(lbb);
            grid.mark_box(lbb, INK_DRAFTED_TEXT);

            ops.push(line_op(ly_ann, [lx, ly_top], [lx + legend_w, ly_top], grammar.text_color, 1));
            ops.push(line_op(ly_ann, [lx + legend_w, ly_top], [lx + legend_w, ly_top - legend_h], grammar.text_color, 1));
            ops.push(line_op(ly_ann, [lx + legend_w, ly_top - legend_h], [lx, ly_top - legend_h], grammar.text_color, 1));
            ops.push(line_op(ly_ann, [lx, ly_top - legend_h], [lx, ly_top], grammar.text_color, 1));

            let title_str = format!("【凡例】換気・気流計画 ({})", grammar.style.as_str());
            let th = grammar.primary_height_mm * scale;
            ops.push(text_op(ly_ann, [lx + 120.0, ly_top - th - 40.0], &title_str, grammar.primary_height_mm, grammar.text_color));
            let hdr_y = ly_top - row_h * 1.1;
            ops.push(line_op(ly_ann, [lx, hdr_y], [lx + legend_w, hdr_y], grammar.text_color, 1));

            for (idx, g) in groups.iter().enumerate() {
                let ry = hdr_y - (idx as f64) * row_h;
                let swatch_x = lx + 260.0;
                let swatch_y = ry - row_h * 0.5;
                match g.kind {
                    EquipKind::FloorGrille | EquipKind::VentGrille => {
                        ops.push(line_op(ly_ann, [swatch_x - 120.0, swatch_y - 45.0], [swatch_x + 120.0, swatch_y - 45.0], grammar.equip_color, 1));
                        ops.push(line_op(ly_ann, [swatch_x + 120.0, swatch_y - 45.0], [swatch_x + 120.0, swatch_y + 45.0], grammar.equip_color, 1));
                        ops.push(line_op(ly_ann, [swatch_x + 120.0, swatch_y + 45.0], [swatch_x - 120.0, swatch_y + 45.0], grammar.equip_color, 1));
                        ops.push(line_op(ly_ann, [swatch_x - 120.0, swatch_y + 45.0], [swatch_x - 120.0, swatch_y - 45.0], grammar.equip_color, 1));
                    }
                    EquipKind::ReturnGrille => {
                        ops.push(line_op(ly_ann, [swatch_x - 75.0, swatch_y - 75.0], [swatch_x + 75.0, swatch_y - 75.0], grammar.equip_color, 1));
                        ops.push(line_op(ly_ann, [swatch_x + 75.0, swatch_y - 75.0], [swatch_x + 75.0, swatch_y + 75.0], grammar.equip_color, 1));
                        ops.push(line_op(ly_ann, [swatch_x + 75.0, swatch_y + 75.0], [swatch_x - 75.0, swatch_y + 75.0], grammar.equip_color, 1));
                        ops.push(line_op(ly_ann, [swatch_x - 75.0, swatch_y + 75.0], [swatch_x - 75.0, swatch_y - 75.0], grammar.equip_color, 1));
                        ops.push(line_op(ly_ann, [swatch_x - 75.0, swatch_y - 75.0], [swatch_x + 75.0, swatch_y + 75.0], grammar.equip_color, 1));
                    }
                    _ => {
                        ops.push(super::symbols::arc_op(ly_ann, [swatch_x, swatch_y], 65.0, 0.0, 360.0, grammar.equip_color, 1));
                    }
                }
                let sh = grammar.subnote_height_mm * scale;
                let row_txt = format!("{} ({}箇所)", g.spec, g.anchors.len());
                ops.push(text_op(ly_ann, [lx + 500.0, swatch_y - sh * 0.5], &row_txt, grammar.subnote_height_mm, grammar.text_color));
            }
        }
    }

    let mut crossings = Vec::new();
    for i in 0..grid.leader_segments.len() {
        let (a, b, ga) = grid.leader_segments[i];
        for &(c, d, gb) in &grid.leader_segments[(i + 1)..] {
            if ga != gb && segments_cross(a, b, c, d) {
                crossings.push((ga, gb));
            }
        }
    }

    (
        LayoutOutput {
            ops,
            groups,
            drafted_text_boxes: grid.drafted_text_boxes.clone(),
            leader_segments: grid.leader_segments.clone(),
        },
        crossings,
    )
}

pub fn compose_layout(
    placed: &[PlacedItem],
    grid: &mut InkOccupancyGrid,
    layers: &LayerTargets,
    grammar: &GrammarRules,
    opts: LayoutOpts,
) -> LayoutOutput {
    let pending = build_pending_groups(placed, grid, opts.margin_offset_paper_mm * opts.scale, opts.scale);
    let mut side_overrides: HashMap<usize, MarginSide> = HashMap::new();
    let (initial_out, mut best_crossings) =
        layout_once(placed, &pending, grid, layers, grammar, opts, &side_overrides);

    if best_crossings.is_empty() {
        return initial_out;
    }

    for _ in 0..8 {
        if best_crossings.is_empty() {
            break;
        }
        let mut counts: HashMap<usize, usize> = HashMap::new();
        for &(ga, gb) in &best_crossings {
            *counts.entry(ga).or_insert(0) += 1;
            *counts.entry(gb).or_insert(0) += 1;
        }
        let Some((&target_gid, _)) = counts.iter().max_by(|(ga, ca), (gb, cb)| {
            let anch_a = pending.iter().find(|p| p.id == **ga).map_or(1, |p| p.anchors.len());
            let anch_b = pending.iter().find(|p| p.id == **gb).map_or(1, |p| p.anchors.len());
            ca.cmp(cb).then(anch_b.cmp(&anch_a))
        }) else {
            break;
        };

        let mut improved = false;
        let base_cross_len = best_crossings.len();
        struct SideCand {
            len: usize,
            side: MarginSide,
            crossings: Vec<(usize, usize)>,
        }
        let mut best_cand: Option<SideCand> = None;

        for alt_side in [MarginSide::Bottom, MarginSide::Top, MarginSide::Left, MarginSide::Right] {
            let mut trial = side_overrides.clone();
            trial.insert(target_gid, alt_side);
            let (_out, crs) = layout_once(placed, &pending, grid, layers, grammar, opts, &trial);
            let score_cmp = crs.len();
            if best_cand.as_ref().is_none_or(|bc| score_cmp < bc.len) {
                best_cand = Some(SideCand { len: score_cmp, side: alt_side, crossings: crs });
            }
            if score_cmp == 0 {
                break;
            }
        }

        if let Some(bc) = best_cand {
            if bc.len < base_cross_len {
                side_overrides.insert(target_gid, bc.side);
                best_crossings = bc.crossings;
                improved = true;
            }
        }
        if !improved {
            break;
        }
    }

    // Re-sync grid with final winning layout before returning for verify evaluation
    let (final_out, _) = layout_once(placed, &pending, grid, layers, grammar, opts, &side_overrides);
    final_out
}

pub fn groups_to_json(groups: &[CalloutGroup]) -> Value {
    Value::Arr(
        groups
            .iter()
            .map(|g| {
                Obj::new()
                    .with("id", g.id)
                    .with("kind", g.kind.as_str())
                    .with("side", g.side.as_str())
                    .with("spec", g.spec.as_str())
                    .with("anchorCount", g.anchors.len())
                    .into()
            })
            .collect(),
    )
}
