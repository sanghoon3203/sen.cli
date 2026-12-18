//! Architectural-context spatial placement & wall-aligned orientation solver.

use super::grid::{
    InkOccupancyGrid, INK_DOOR_SWING, INK_DRAFTED_SYMBOL, INK_FIXTURE, INK_TEXT, INK_WALL,
    INK_WINDOW,
};
use super::intent::{expand_room_synonyms, DraftIntent, EquipKind, PlacementHint};
use sen_understand::understand::plan::Plan;
use sen_understand::understand::prim;

#[derive(Clone, Debug)]
pub struct PlacedItem {
    pub kind: EquipKind,
    pub room_name: String,
    pub center: [f64; 2],
    pub angle_deg: f64,
    pub outward_normal: [f64; 2],
    pub size_mm: [f64; 2],
    pub bbox: [f64; 4],
    pub spec: Option<String>,
    pub note: Option<String>,
    pub tag: Option<String>,
    pub arrow_from: Option<[f64; 2]>,
    pub arrow_to: Option<[f64; 2]>,
    pub flow_m3h: Option<f64>,
}

fn room_matches_query(names: &[String], q: &str) -> bool {
    let fq = prim::fold(q).to_ascii_lowercase();
    let syns = expand_room_synonyms(&fq);
    for n in names {
        let fnm = prim::fold(n).to_ascii_lowercase();
        if !fnm.is_empty() && (fnm.contains(&fq) || fq.contains(&fnm)) {
            return true;
        }
        if syns
            .iter()
            .any(|s| fnm.contains(&prim::fold(s).to_ascii_lowercase()))
        {
            return true;
        }
    }
    false
}

fn room_bbox_center(bb: [f64; 4]) -> [f64; 2] {
    [(bb[0] + bb[2]) * 0.5, (bb[1] + bb[3]) * 0.5]
}

fn sym_bbox(center: [f64; 2], angle_deg: f64, size_mm: [f64; 2]) -> [f64; 4] {
    let r = angle_deg.to_radians();
    let (c, s) = (r.cos().abs(), r.sin().abs());
    let hw = (size_mm[0] * c + size_mm[1] * s) * 0.5;
    let hh = (size_mm[0] * s + size_mm[1] * c) * 0.5;
    [center[0] - hw, center[1] - hh, center[0] + hw, center[1] + hh]
}

fn wall_tangent_angle(a: [f64; 2], b: [f64; 2]) -> f64 {
    let dx = (b[0] - a[0]).abs();
    let dy = (b[1] - a[1]).abs();
    if dx >= dy { 0.0 } else { 90.0 }
}

fn resolve_target_room_indices(plan: &Plan, query: Option<&str>) -> Vec<usize> {
    if let Some(q) = query {
        let matches: Vec<usize> = plan
            .rooms
            .iter()
            .enumerate()
            .filter(|(_, r)| room_matches_query(&r.names, q))
            .map(|(i, _)| i)
            .collect();
        if !matches.is_empty() {
            return matches;
        }
    }
    let mut hab: Vec<(usize, f64)> = plan
        .rooms
        .iter()
        .enumerate()
        .filter(|(_, r)| r.area >= 3.5)
        .map(|(i, r)| (i, r.area))
        .collect();
    hab.sort_by(|a, b| b.1.total_cmp(&a.1));
    hab.into_iter().map(|(i, _)| i).collect()
}

fn score_candidate_box(
    grid: &InkOccupancyGrid,
    bb: [f64; 4],
    room_bb: [f64; 4],
) -> f64 {
    let mut score = 0.0;
    if grid.overlaps_door_swing(bb) || grid.count_mask(bb, INK_DOOR_SWING) > 0 {
        score -= 10_000.0;
    }
    if grid.overlaps_base_text(bb) || grid.count_mask(bb, INK_TEXT) > 0 {
        score -= 6_000.0;
    }
    if grid.count_mask(bb, INK_DRAFTED_SYMBOL) > 0 {
        score -= 4_500.0;
    }
    score -= grid.count_mask(bb, INK_WALL) as f64 * 800.0;
    score -= grid.count_mask(bb, INK_FIXTURE) as f64 * 120.0;
    // Penalize protruding outside target room
    let pad = 60.0;
    if bb[0] < room_bb[0] + pad
        || bb[2] > room_bb[2] - pad
        || bb[1] < room_bb[1] + pad
        || bb[3] > room_bb[3] - pad
    {
        score -= 2_500.0;
    }
    score
}

fn exterior_normal_for_room_edge(room_bb: [f64; 4], pt: [f64; 2], _plan_box: [f64; 4]) -> ([f64; 2], f64) {
    let dl = (pt[0] - room_bb[0]).abs();
    let dr = (room_bb[2] - pt[0]).abs();
    let db = (pt[1] - room_bb[1]).abs();
    let dt = (room_bb[3] - pt[1]).abs();
    let min_d = dl.min(dr).min(db).min(dt);
    if (min_d - dl).abs() < 1e-3 {
        ([-1.0, 0.0], 90.0)
    } else if (min_d - dr).abs() < 1e-3 {
        ([1.0, 0.0], 90.0)
    } else if (min_d - db).abs() < 1e-3 {
        ([0.0, -1.0], 0.0)
    } else {
        ([0.0, 1.0], 0.0)
    }
}

fn place_floor_grille(
    intent: &DraftIntent,
    room_bb: [f64; 4],
    room_name: &str,
    room_idx: Option<usize>,
    plan: &Plan,
    grid: &InkOccupancyGrid,
    variant_rank: usize,
) -> PlacedItem {
    let rw = (room_bb[2] - room_bb[0]).abs();
    let rh = (room_bb[3] - room_bb[1]).abs();
    let mut size = intent.size_mm.unwrap_or([807.0, 165.0]);
    if rw.max(rh) < 1500.0 {
        size = [693.0, 150.0];
    }

    let rcen = room_bbox_center(room_bb);
    let mut cands: Vec<([f64; 2], f64, f64)> = Vec::new(); // (center, angle_deg, score)

    // 1. If preferred_xy supplied (e.g. from sen_sim physics), evaluate near preferred_xy snapped to nearest edge axis
    if let Some(pxy) = intent.preferred_xy {
        let (_, ang) = exterior_normal_for_room_edge(room_bb, pxy, grid.plan_box);
        let hw = if ang == 0.0 { size[0] * 0.5 } else { size[1] * 0.5 };
        let hh = if ang == 0.0 { size[1] * 0.5 } else { size[0] * 0.5 };
        let cx = pxy[0].clamp(room_bb[0] + hw + 140.0, (room_bb[2] - hw - 140.0).max(room_bb[0] + hw + 140.0));
        let cy = pxy[1].clamp(room_bb[1] + hh + 140.0, (room_bb[3] - hh - 140.0).max(room_bb[1] + hh + 140.0));
        for &(dx, dy) in &[(0.0, 0.0), (250.0, 0.0), (-250.0, 0.0), (0.0, 250.0), (0.0, -250.0)] {
            let cand_pt = [cx + dx, cy + dy];
            let bb = sym_bbox(cand_pt, ang, size);
            let sc = score_candidate_box(grid, bb, room_bb) + 600.0 - (dx.hypot(dy) * 0.2);
            cands.push((cand_pt, ang, sc));
        }
    }

    // 2. Window openings belonging to this room
    let mut anchors_with_angles: Vec<([f64; 2], f64, f64)> = Vec::new(); // (edge_pt, tangent_deg, bonus)
    if let Some(ri) = room_idx {
        for &oi in &plan.rooms[ri].openings {
            let op = &plan.openings[oi];
            if op.kind == "window" {
                let tang = op
                    .walls
                    .first()
                    .and_then(|&wi| plan.walls.get(wi))
                    .map(|w| wall_tangent_angle(w.a, w.b))
                    .unwrap_or_else(|| exterior_normal_for_room_edge(room_bb, op.at, grid.plan_box).1);
                anchors_with_angles.push((op.at, tang, 450.0));
            }
        }
    }

    // 3. Exterior room faces (bottom/top/left/right)
    let pb = grid.plan_box;
    let mut edges = vec![
        ([rcen[0], room_bb[1]], 0.0, (room_bb[1] - pb[1]).abs()),
        ([rcen[0], room_bb[3]], 0.0, (pb[3] - room_bb[3]).abs()),
        ([room_bb[0], rcen[1]], 90.0, (room_bb[0] - pb[0]).abs()),
        ([room_bb[2], rcen[1]], 90.0, (pb[2] - room_bb[2]).abs()),
    ];
    edges.sort_by(|a, b| a.2.total_cmp(&b.2));
    for (ept, tang, dist_to_pb) in edges {
        let ext_bonus = if dist_to_pb < 500.0 { 300.0 } else { 50.0 };
        anchors_with_angles.push((ept, tang, ext_bonus));
    }

    for (edge_pt, ang, bonus) in anchors_with_angles {
        for &inward in &[260.0_f64, 340.0, 440.0] {
            for &shift in &[0.0_f64, -450.0, 450.0, -900.0, 900.0] {
                let pt = if ang == 0.0 {
                    let y = if (edge_pt[1] - room_bb[1]).abs() < (room_bb[3] - edge_pt[1]).abs() {
                        room_bb[1] + inward
                    } else {
                        room_bb[3] - inward
                    };
                    let hw = size[0] * 0.5 + 160.0;
                    let x = if room_bb[2] - room_bb[0] > 2.0 * hw {
                        (edge_pt[0] + shift).clamp(room_bb[0] + hw, room_bb[2] - hw)
                    } else {
                        rcen[0]
                    };
                    [x, y]
                } else {
                    let x = if (edge_pt[0] - room_bb[0]).abs() < (room_bb[2] - edge_pt[0]).abs() {
                        room_bb[0] + inward
                    } else {
                        room_bb[2] - inward
                    };
                    let hh = size[0] * 0.5 + 160.0;
                    let y = if room_bb[3] - room_bb[1] > 2.0 * hh {
                        (edge_pt[1] + shift).clamp(room_bb[1] + hh, room_bb[3] - hh)
                    } else {
                        rcen[1]
                    };
                    [x, y]
                };
                let bb = sym_bbox(pt, ang, size);
                let mut sc = score_candidate_box(grid, bb, room_bb) + bonus - shift.abs() * 0.05;
                if matches!(intent.hint, PlacementHint::RoomCenter) {
                    sc -= pt[0].hypot(pt[1]) * 0.01;
                }
                if grid.count_mask(bb, INK_WINDOW) > 0 {
                    sc += 40.0;
                }
                cands.push((pt, ang, sc));
            }
        }
    }

    // Room center fallback candidate
    for &ang in &[0.0, 90.0] {
        let bb = sym_bbox(rcen, ang, size);
        cands.push((rcen, ang, score_candidate_box(grid, bb, room_bb)));
    }

    cands.sort_by(|a, b| b.2.total_cmp(&a.2));
    let picked = cands.get(variant_rank).or_else(|| cands.first()).copied().unwrap_or((rcen, 0.0, 0.0));
    PlacedItem {
        kind: EquipKind::FloorGrille,
        room_name: room_name.to_owned(),
        center: picked.0,
        angle_deg: picked.1,
        outward_normal: [0.0, 1.0],
        size_mm: size,
        bbox: sym_bbox(picked.0, picked.1, size),
        spec: intent.spec.clone(),
        note: intent.note.clone(),
        tag: intent.tag.clone(),
        arrow_from: None,
        arrow_to: None,
        flow_m3h: None,
    }
}

fn place_wall_vent(
    intent: &DraftIntent,
    room_bb: [f64; 4],
    room_name: &str,
    grid: &InkOccupancyGrid,
    variant_rank: usize,
) -> PlacedItem {
    let pb = grid.plan_box;
    let rcen = room_bbox_center(room_bb);
    let size = [240.0, 240.0];

    // Evaluate the 4 exterior directions from this room (preferring faces closest to building perimeter)
    let mut face_cands: Vec<([f64; 2], [f64; 2], f64, f64)> = Vec::new(); // (center, outward, ang, score)
    let faces = [
        ([rcen[0], room_bb[1]], [0.0, -1.0], 0.0, (room_bb[1] - pb[1]).abs(), true),
        ([rcen[0], room_bb[3]], [0.0, 1.0], 0.0, (pb[3] - room_bb[3]).abs(), true),
        ([room_bb[0], rcen[1]], [-1.0, 0.0], 90.0, (room_bb[0] - pb[0]).abs(), false),
        ([room_bb[2], rcen[1]], [1.0, 0.0], 90.0, (pb[2] - room_bb[2]).abs(), false),
    ];

    for (base_pt, out_n, ang, ext_dist, horiz) in faces {
        for &shift in &[0.0, 350.0, -350.0, 700.0, -700.0] {
            let mut pt = [
                base_pt[0] - out_n[0] * 140.0,
                base_pt[1] - out_n[1] * 140.0,
            ];
            if horiz {
                let hw = 220.0;
                if room_bb[2] - room_bb[0] > 2.0 * hw {
                    pt[0] = (pt[0] + shift).clamp(room_bb[0] + hw, room_bb[2] - hw);
                }
            } else {
                let hh = 220.0;
                if room_bb[3] - room_bb[1] > 2.0 * hh {
                    pt[1] = (pt[1] + shift).clamp(room_bb[1] + hh, room_bb[3] - hh);
                }
            }
            let bb = [
                (pt[0] - 110.0).min(pt[0] + out_n[0] * 300.0 - 90.0),
                (pt[1] - 110.0).min(pt[1] + out_n[1] * 300.0 - 90.0),
                (pt[0] + 110.0).max(pt[0] + out_n[0] * 300.0 + 90.0),
                (pt[1] + 110.0).max(pt[1] + out_n[1] * 300.0 + 90.0),
            ];
            let mut sc = if ext_dist < 400.0 { 1500.0 } else { -ext_dist * 0.5 };
            if grid.overlaps_base_text([pt[0] - 120.0, pt[1] - 120.0, pt[0] + 120.0, pt[1] + 120.0]) {
                sc -= 5000.0;
            }
            if grid.count_mask(bb, INK_DRAFTED_SYMBOL) > 0 {
                sc -= 4000.0;
            }
            if grid.overlaps_door_swing([pt[0] - 100.0, pt[1] - 100.0, pt[0] + 100.0, pt[1] + 100.0]) {
                sc -= 5000.0;
            }
            if grid.count_mask([pt[0] - 110.0, pt[1] - 110.0, pt[0] + 110.0, pt[1] + 110.0], INK_WINDOW) > 0 {
                sc -= 2000.0;
            }
            sc -= shift.abs() * 0.05;
            face_cands.push((pt, out_n, ang, sc));
        }
    }

    face_cands.sort_by(|a, b| b.3.total_cmp(&a.3));
    let picked = face_cands
        .get(variant_rank)
        .or_else(|| face_cands.first())
        .copied()
        .unwrap_or((rcen, [0.0, 1.0], 0.0, 0.0));

    PlacedItem {
        kind: intent.kind,
        room_name: room_name.to_owned(),
        center: picked.0,
        angle_deg: picked.2,
        outward_normal: picked.1,
        size_mm: size,
        bbox: sym_bbox(picked.0, 0.0, size),
        spec: intent.spec.clone(),
        note: intent.note.clone(),
        tag: intent.tag.clone(),
        arrow_from: None,
        arrow_to: None,
        flow_m3h: None,
    }
}

fn place_return_grille(
    intent: &DraftIntent,
    room_bb: [f64; 4],
    room_name: &str,
    grid: &InkOccupancyGrid,
    variant_rank: usize,
) -> PlacedItem {
    let base_sz = intent.size_mm.unwrap_or([600.0, 600.0]);
    let rw = (room_bb[2] - room_bb[0]).abs();
    let rh = (room_bb[3] - room_bb[1]).abs();
    let sz = if rw < 900.0 || rh < 900.0 {
        [rw.min(rh).clamp(350.0, base_sz[0]), rw.min(rh).clamp(350.0, base_sz[1])]
    } else {
        base_sz
    };

    let rcen = room_bbox_center(room_bb);
    let mut cands: Vec<([f64; 2], f64)> = Vec::new();
    let step = 200.0_f64;
    for ix in -4_isize..=4 {
        for iy in -4_isize..=4 {
            let pt = [rcen[0] + ix as f64 * step, rcen[1] + iy as f64 * step];
            let bb = sym_bbox(pt, 0.0, sz);
            let sc = score_candidate_box(grid, bb, room_bb) - (ix.abs() + iy.abs()) as f64 * 25.0;
            cands.push((pt, sc));
        }
    }
    cands.sort_by(|a, b| b.1.total_cmp(&a.1));
    let picked = cands
        .get(variant_rank)
        .or_else(|| cands.first())
        .copied()
        .unwrap_or((rcen, 0.0));
    PlacedItem {
        kind: EquipKind::ReturnGrille,
        room_name: room_name.to_owned(),
        center: picked.0,
        angle_deg: 0.0,
        outward_normal: [0.0, 1.0],
        size_mm: sz,
        bbox: sym_bbox(picked.0, 0.0, sz),
        spec: intent.spec.clone(),
        note: intent.note.clone(),
        tag: intent.tag.clone(),
        arrow_from: None,
        arrow_to: None,
        flow_m3h: None,
    }
}

fn place_interior_wall_item(
    intent: &DraftIntent,
    room_bb: [f64; 4],
    room_name: &str,
    grid: &InkOccupancyGrid,
) -> PlacedItem {
    let rcen = room_bbox_center(room_bb);
    let size = intent.size_mm.unwrap_or_else(|| {
        if intent.kind == EquipKind::FurringWall {
            [1200.0, 117.5]
        } else {
            [910.0, 60.0]
        }
    });
    let pt = [rcen[0], room_bb[3] - size[1] * 0.6];
    let _ = grid;
    PlacedItem {
        kind: intent.kind,
        room_name: room_name.to_owned(),
        center: pt,
        angle_deg: 0.0,
        outward_normal: [0.0, 1.0],
        size_mm: size,
        bbox: sym_bbox(pt, 0.0, size),
        spec: intent.spec.clone(),
        note: intent.note.clone(),
        tag: intent.tag.clone(),
        arrow_from: None,
        arrow_to: None,
        flow_m3h: None,
    }
}

fn place_airflow_arrow(intent: &DraftIntent, plan: &Plan) -> Option<PlacedItem> {
    let find_cen = |q: &Option<String>| -> Option<([f64; 2], String)> {
        let q = q.as_deref()?;
        let idxs = resolve_target_room_indices(plan, Some(q));
        let ri = *idxs.first()?;
        let r = &plan.rooms[ri];
        Some((room_bbox_center(r.bbox), r.names.first().cloned().unwrap_or_else(|| q.to_owned())))
    };
    let (ca, na) = find_cen(&intent.from_room)?;
    let (cb, nb) = find_cen(&intent.to_room)?;
    let dx = cb[0] - ca[0];
    let dy = cb[1] - ca[1];
    let len = dx.hypot(dy);
    if len < 200.0 {
        return None;
    }
    let a = [ca[0] + dx * 0.28, ca[1] + dy * 0.28];
    let b = [ca[0] + dx * 0.72, ca[1] + dy * 0.72];
    let cen = [(a[0] + b[0]) * 0.5, (a[1] + b[1]) * 0.5];
    let ang = dy.atan2(dx).to_degrees();
    Some(PlacedItem {
        kind: EquipKind::AirflowArrow,
        room_name: format!("{na}->{nb}"),
        center: cen,
        angle_deg: ang,
        outward_normal: [dx / len, dy / len],
        size_mm: [len * 0.44, 160.0],
        bbox: [a[0].min(b[0]) - 60.0, a[1].min(b[1]) - 60.0, a[0].max(b[0]) + 60.0, a[1].max(b[1]) + 60.0],
        spec: intent.flow_m3h.map(|m| format!("{na}->{nb} ({m:.0}m3/h)")),
        note: None,
        tag: None,
        arrow_from: Some(a),
        arrow_to: Some(b),
        flow_m3h: intent.flow_m3h,
    })
}

pub fn place_all_items(
    intents: &[DraftIntent],
    plan: &Plan,
    grid: &mut InkOccupancyGrid,
    variant_rank: usize,
) -> Vec<PlacedItem> {
    let mut placed = Vec::new();
    let fallback_bb = [
        grid.plan_box[0] + 200.0,
        grid.plan_box[1] + 200.0,
        (grid.plan_box[2] - 200.0).max(grid.plan_box[0] + 1000.0),
        (grid.plan_box[3] - 200.0).max(grid.plan_box[1] + 1000.0),
    ];

    let mut used_room_occurrence: std::collections::HashMap<usize, usize> = std::collections::HashMap::new();

    for intent in intents {
        if intent.kind == EquipKind::AirflowArrow {
            if let Some(item) = place_airflow_arrow(intent, plan) {
                placed.push(item);
            }
            continue;
        }

        let target_rooms = resolve_target_room_indices(plan, intent.room_query.as_deref());
        for c_idx in 0..intent.count {
            let (ri_opt, room_bb, room_name) = if !target_rooms.is_empty() {
                let ri = target_rooms[c_idx % target_rooms.len()];
                let r = &plan.rooms[ri];
                let nm = r.names.first().cloned().unwrap_or_else(|| format!("室{}", ri + 1));
                (Some(ri), r.bbox, nm)
            } else {
                (None, fallback_bb, intent.room_query.clone().unwrap_or_else(|| "居室".to_owned()))
            };

            let occ = ri_opt.map(|ri| {
                let e = used_room_occurrence.entry(ri).or_insert(0);
                let cur = *e;
                *e += 1;
                cur
            }).unwrap_or(c_idx);
            let eff_rank = variant_rank + (occ % 3);

            let item = match intent.kind {
                EquipKind::FloorGrille => place_floor_grille(intent, room_bb, &room_name, ri_opt, plan, grid, eff_rank),
                EquipKind::PipeFan | EquipKind::ExhaustGrille | EquipKind::SupplyVent => {
                    place_wall_vent(intent, room_bb, &room_name, grid, variant_rank)
                }
                EquipKind::ReturnGrille => place_return_grille(intent, room_bb, &room_name, grid, variant_rank),
                EquipKind::VentGrille | EquipKind::FurringWall => {
                    place_interior_wall_item(intent, room_bb, &room_name, grid)
                }
                EquipKind::AirflowArrow => continue,
            };

            grid.mark_box(item.bbox, INK_DRAFTED_SYMBOL);
            placed.push(item);
        }
    }
    placed
}
