//! Closed-loop self-critique & iterative repair (`verify_and_repair`) enforcing hard
//! human-readability gates.

use super::anchor::{place_all_items, PlacedItem};
use super::grid::{boxes_overlap, segments_cross, InkOccupancyGrid};
use super::intent::{is_core_arch_layer, ComposePlan, EquipKind, LayerTargets};
use super::layout::{compose_layout, CalloutGroup, LayoutOpts, LayoutOutput, MarginSide};
use sen_core::json::{Obj, Value};
use sen_understand::understand::plan::Plan;

#[derive(Clone, Debug)]
pub struct AuditMetrics {
    pub base_text_collision_pct: f64,
    pub draft_text_self_collision_count: usize,
    pub leader_crossing_count: usize,
    pub door_swing_interference_count: usize,
    pub leader_ortho45_pct: f64,
    pub margin_column_x_dev_paper_mm: f64,
    pub core_layer_untouched: bool,
    pub passed: bool,
    pub repair_iterations: usize,
}

impl AuditMetrics {
    pub fn to_json(&self) -> Value {
        Obj::new()
            .with("baseTextCollisionPct", (self.base_text_collision_pct * 100.0).round() / 100.0)
            .with("draftTextSelfCollisionCount", self.draft_text_self_collision_count)
            .with("leaderCrossingCount", self.leader_crossing_count)
            .with("doorSwingInterferenceCount", self.door_swing_interference_count)
            .with("leaderOrtho45Pct", (self.leader_ortho45_pct * 10.0).round() / 10.0)
            .with("marginColumnXDeviationPaperMm", (self.margin_column_x_dev_paper_mm * 100.0).round() / 100.0)
            .with("coreLayerUntouched", self.core_layer_untouched)
            .with("passed", self.passed)
            .with("repairIterations", self.repair_iterations)
            .into()
    }

    fn penalty_score(&self) -> f64 {
        self.base_text_collision_pct * 100.0
            + self.draft_text_self_collision_count as f64 * 500.0
            + self.leader_crossing_count as f64 * 1000.0
            + self.door_swing_interference_count as f64 * 800.0
            + (100.0 - self.leader_ortho45_pct).max(0.0) * 10.0
            + self.margin_column_x_dev_paper_mm * 50.0
            + if self.core_layer_untouched { 0.0 } else { 10_000.0 }
    }
}

pub fn evaluate_layout(
    placed: &[PlacedItem],
    layout: &LayoutOutput,
    grid: &InkOccupancyGrid,
    scale: f64,
    repair_iterations: usize,
) -> AuditMetrics {
    let total_texts = layout.drafted_text_boxes.len();
    let base_collisions = layout
        .drafted_text_boxes
        .iter()
        .filter(|&&tb| grid.overlaps_base_text(tb))
        .count();
    let base_pct = if total_texts > 0 {
        base_collisions as f64 * 100.0 / total_texts as f64
    } else {
        0.0
    };

    let mut self_collisions = 0usize;
    for i in 0..layout.drafted_text_boxes.len() {
        for j in (i + 1)..layout.drafted_text_boxes.len() {
            if boxes_overlap(layout.drafted_text_boxes[i], layout.drafted_text_boxes[j]) {
                self_collisions += 1;
            }
        }
    }

    let mut leader_crossings = 0usize;
    for i in 0..layout.leader_segments.len() {
        let (a, b, ga) = layout.leader_segments[i];
        for &(c, d, gb) in &layout.leader_segments[(i + 1)..] {
            if ga != gb && segments_cross(a, b, c, d) {
                leader_crossings += 1;
            }
        }
    }

    let door_inter = placed
        .iter()
        .filter(|it| matches!(it.kind, EquipKind::FloorGrille | EquipKind::ReturnGrille))
        .filter(|it| grid.overlaps_door_swing(it.bbox))
        .count();

    let mut ortho45 = 0usize;
    for &(a, b, _) in &layout.leader_segments {
        let dx = (b[0] - a[0]).abs();
        let dy = (b[1] - a[1]).abs();
        let deg = dy.atan2(dx).to_degrees();
        if deg <= 2.5 || deg >= 87.5 || (deg - 45.0).abs() <= 2.5 {
            ortho45 += 1;
        }
    }
    let ortho45_pct = if layout.leader_segments.is_empty() {
        100.0
    } else {
        ortho45 as f64 * 100.0 / layout.leader_segments.len() as f64
    };

    let mut max_x_dev_paper = 0.0f64;
    for side in [MarginSide::Right, MarginSide::Left] {
        let xs: Vec<f64> = layout
            .groups
            .iter()
            .filter(|g| g.side == side)
            .map(|g| g.box_bbox[0])
            .collect();
        if xs.len() >= 2 {
            let mean_x = xs.iter().sum::<f64>() / xs.len() as f64;
            for x in xs {
                max_x_dev_paper = max_x_dev_paper.max((x - mean_x).abs() / scale.max(1.0));
            }
        }
    }

    let core_untouched = layout.ops.iter().all(|op| {
        op.get("entity")
            .and_then(|e| e.get("layer"))
            .and_then(Value::as_str)
            .is_none_or(|lid| !is_core_arch_layer(lid))
    });

    let passed = base_pct <= 2.0
        && self_collisions == 0
        && leader_crossings == 0
        && door_inter == 0
        && ortho45_pct >= 85.0
        && max_x_dev_paper <= 1.0
        && core_untouched;

    AuditMetrics {
        base_text_collision_pct: base_pct,
        draft_text_self_collision_count: self_collisions,
        leader_crossing_count: leader_crossings,
        door_swing_interference_count: door_inter,
        leader_ortho45_pct: ortho45_pct,
        margin_column_x_dev_paper_mm: max_x_dev_paper,
        core_layer_untouched: core_untouched,
        passed,
        repair_iterations,
    }
}

pub struct VerifiedCompose {
    pub placed: Vec<PlacedItem>,
    pub groups: Vec<CalloutGroup>,
    pub ops: Vec<Value>,
    pub audit: AuditMetrics,
}

pub fn run_compose_with_repair(
    compose: &ComposePlan,
    plan: &Plan,
    grid: &mut InkOccupancyGrid,
    layers: &LayerTargets,
    scale: f64,
) -> VerifiedCompose {
    // Try up to 4 self-critique & repair passes varying margin offsets, column orientation, and anchor variant
    let attempts: [(f64, usize, bool, bool); 4] = [
        (22.0, 0, compose.include_legend, false),
        (30.0, 1, compose.include_legend, false),
        (40.0, 1, compose.include_legend, true),
        (48.0, 2, false, true),
    ];

    let mut best: Option<(f64, VerifiedCompose)> = None;

    for (pass_idx, &(margin_p, variant_rank, legend, flip)) in attempts.iter().enumerate() {
        grid.clear_drafted();
        let placed = place_all_items(&compose.intents, plan, grid, variant_rank);
        let layout = compose_layout(
            &placed,
            grid,
            layers,
            &compose.grammar,
            LayoutOpts {
                scale,
                margin_offset_paper_mm: margin_p,
                include_legend: legend,
                flip_sides: flip,
            },
        );
        let audit = evaluate_layout(&placed, &layout, grid, scale, pass_idx + 1);
        let sc = audit.penalty_score();
        let passed = audit.passed;
        let candidate = VerifiedCompose {
            placed,
            groups: layout.groups,
            ops: layout.ops,
            audit,
        };
        if best.as_ref().is_none_or(|(bsc, _)| sc < *bsc) {
            best = Some((sc, candidate));
        }
        if passed {
            break;
        }
    }

    best.map(|(_, v)| v).expect("at least one compose pass runs")
}
