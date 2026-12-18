//! 2D `InkOccupancyGrid` & exact architectural obstacle registry (model-mm space).
//! Populates barriers from both recognized `Plan` elements and ALL nearby `Flat` entities
//! so multi-view sheets never suffer off-view annotation collisions.

use sen_understand::understand::plan::Plan;
use sen_understand::understand::prim::{Flat, Shape};
use std::collections::HashSet;

pub const INK_WALL: u8 = 1 << 0;
pub const INK_DOOR_SWING: u8 = 1 << 1;
pub const INK_WINDOW: u8 = 1 << 2;
pub const INK_TEXT: u8 = 1 << 3;
pub const INK_FIXTURE: u8 = 1 << 4;
pub const INK_DRAFTED_SYMBOL: u8 = 1 << 5;
pub const INK_DRAFTED_TEXT: u8 = 1 << 6;
pub const INK_LEADER: u8 = 1 << 7;

#[inline]
pub fn boxes_overlap(a: [f64; 4], b: [f64; 4]) -> bool {
    a[0] < b[2] && a[2] > b[0] && a[1] < b[3] && a[3] > b[1]
}

#[inline]
pub fn box_area(b: [f64; 4]) -> f64 {
    ((b[2] - b[0]).max(0.0)) * ((b[3] - b[1]).max(0.0))
}

#[inline]
pub fn overlap_area(a: [f64; 4], b: [f64; 4]) -> f64 {
    let x0 = a[0].max(b[0]);
    let y0 = a[1].max(b[1]);
    let x1 = a[2].min(b[2]);
    let y1 = a[3].min(b[3]);
    if x1 <= x0 || y1 <= y0 {
        0.0
    } else {
        (x1 - x0) * (y1 - y0)
    }
}

pub fn segments_cross(a: [f64; 2], b: [f64; 2], c: [f64; 2], d: [f64; 2]) -> bool {
    let eps = 1e-3;
    let abx0 = a[0].min(b[0]) - eps;
    let abx1 = a[0].max(b[0]) + eps;
    let aby0 = a[1].min(b[1]) - eps;
    let aby1 = a[1].max(b[1]) + eps;
    let cdx0 = c[0].min(d[0]) - eps;
    let cdx1 = c[0].max(d[0]) + eps;
    let cdy0 = c[1].min(d[1]) - eps;
    let cdy1 = c[1].max(d[1]) + eps;
    if abx1 < cdx0 || cdx1 < abx0 || aby1 < cdy0 || cdy1 < aby0 {
        return false;
    }
    let cross = |p: [f64; 2], q: [f64; 2], r: [f64; 2]| {
        (q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0])
    };
    let d1 = cross(c, d, a);
    let d2 = cross(c, d, b);
    let d3 = cross(a, b, c);
    let d4 = cross(a, b, d);
    ((d1 > eps && d2 < -eps) || (d1 < -eps && d2 > eps))
        && ((d3 > eps && d4 < -eps) || (d3 < -eps && d4 > eps))
}

#[derive(Clone)]
pub struct InkOccupancyGrid {
    pub x0: f64,
    pub y0: f64,
    pub cell: f64,
    pub w: usize,
    pub h: usize,
    pub cells: Vec<u8>,
    pub plan_box: [f64; 4],
    pub base_text_boxes: Vec<[f64; 4]>,
    pub door_swing_circles: Vec<([f64; 2], f64)>,
    pub drafted_text_boxes: Vec<[f64; 4]>,
    pub leader_segments: Vec<([f64; 2], [f64; 2], usize)>,
}

impl InkOccupancyGrid {
    pub fn build(flat: &Flat, plan: &Plan, plan_box: [f64; 4], scale: f64, target_layer: &str) -> Self {
        let margin_pad = (scale * 90.0).max(4500.0);
        let x0 = plan_box[0] - margin_pad;
        let y0 = plan_box[1] - margin_pad;
        let x1 = plan_box[2] + margin_pad;
        let y1 = plan_box[3] + margin_pad;
        let cell = 50.0;
        let w = (((x1 - x0) / cell).ceil() as usize).clamp(16, 1600);
        let h = (((y1 - y0) / cell).ceil() as usize).clamp(16, 1600);

        let mut grid = Self {
            x0,
            y0,
            cell,
            w,
            h,
            cells: vec![0; w * h],
            plan_box,
            base_text_boxes: Vec::new(),
            door_swing_circles: Vec::new(),
            drafted_text_boxes: Vec::new(),
            leader_segments: Vec::new(),
        };

        let mut wall_face_ids: HashSet<usize> = HashSet::new();
        for wall in &plan.walls {
            for &fi in &wall.faces {
                wall_face_ids.insert(fi);
            }
            grid.mark_line(wall.a, wall.b, (wall.thickness * 0.5).max(60.0), INK_WALL);
        }

        for op in &plan.openings {
            if op.kind == "door" {
                let r = (op.width * 0.92).clamp(450.0, 980.0);
                grid.door_swing_circles.push((op.at, r));
                grid.mark_circle(op.at, r, INK_DOOR_SWING);
            } else if op.kind == "window" {
                let r = (op.width * 0.5).clamp(180.0, 1200.0);
                grid.mark_box([op.at[0] - r, op.at[1] - 120.0, op.at[0] + r, op.at[1] + 120.0], INK_WINDOW);
            }
        }

        for st in &plan.stairs {
            grid.mark_box(st.bbox, INK_WALL | INK_FIXTURE);
        }

        let region = [x0, y0, x1, y1];
        for (idx, p) in flat.prims.iter().enumerate() {
            if p.layer_id() == target_layer {
                continue;
            }
            match &p.shape {
                Shape::Text { at, end, h: th, .. } => {
                    if !at[0].is_finite() || !at[1].is_finite() || at[0].abs() > 1e7 || at[1].abs() > 1e7 {
                        continue;
                    }
                    let ex = if end[0].is_finite() && end[0].abs() <= 1e7 {
                        end[0]
                    } else {
                        at[0] + (*th).max(60.0) * 3.0
                    };
                    let ey = if end[1].is_finite() && end[1].abs() <= 1e7 {
                        end[1]
                    } else {
                        at[1]
                    };
                    let hh = th.clamp(30.0, 800.0);
                    let pad = (hh * 0.15).max(15.0);
                    let bb = [at[0].min(ex) - pad, at[1].min(ey) - pad, at[0].max(ex) + pad, at[1].max(ey) + hh + pad];
                    if boxes_overlap(bb, region) {
                        grid.mark_box(bb, INK_TEXT);
                        grid.base_text_boxes.push(bb);
                    }
                }
                Shape::Dim { a, b, at, h: th, .. } => {
                    if [a[0], a[1], b[0], b[1], at[0], at[1]].iter().any(|v| !v.is_finite() || v.abs() > 1e7) {
                        continue;
                    }
                    let lbb = [a[0].min(b[0]), a[1].min(b[1]), a[0].max(b[0]), a[1].max(b[1])];
                    if boxes_overlap(lbb, region) {
                        grid.mark_line(*a, *b, 40.0, INK_FIXTURE);
                    }
                    let hh = th.clamp(30.0, 600.0);
                    let tbb = [at[0] - hh, at[1] - 15.0, at[0] + hh * 2.5, at[1] + hh + 15.0];
                    if boxes_overlap(tbb, region) {
                        grid.mark_box(tbb, INK_TEXT);
                        grid.base_text_boxes.push(tbb);
                    }
                }
                Shape::Line { a, b } => {
                    if wall_face_ids.contains(&idx)
                        || a.iter().chain(b.iter()).any(|v| !v.is_finite() || v.abs() > 1e7)
                    {
                        continue;
                    }
                    let len = (b[0] - a[0]).hypot(b[1] - a[1]);
                    if len > 4500.0 || len < 15.0 {
                        continue;
                    }
                    let lbb = [a[0].min(b[0]), a[1].min(b[1]), a[0].max(b[0]), a[1].max(b[1])];
                    if boxes_overlap(lbb, region) {
                        // Also mark adjacent view texts/entities as hard fixture obstacles when outside plan_box
                        let mask = if !boxes_overlap(lbb, plan_box) { INK_TEXT | INK_FIXTURE } else { INK_FIXTURE };
                        grid.mark_line(*a, *b, 25.0, mask);
                    }
                }
                Shape::Arc { c, r, .. } => {
                    if !c[0].is_finite() || !c[1].is_finite() || !r.is_finite() || *r <= 0.0 || *r > 2000.0 {
                        continue;
                    }
                    let abb = [c[0] - r, c[1] - r, c[0] + r, c[1] + r];
                    if boxes_overlap(abb, region) {
                        grid.mark_circle(*c, *r, INK_FIXTURE);
                    }
                }
                _ => {}
            }
        }

        grid
    }

    pub fn clear_drafted(&mut self) {
        let keep = !(INK_DRAFTED_SYMBOL | INK_DRAFTED_TEXT | INK_LEADER);
        for c in &mut self.cells {
            *c &= keep;
        }
        self.drafted_text_boxes.clear();
        self.leader_segments.clear();
    }

    fn grid_range(&self, bb: [f64; 4]) -> Option<(usize, usize, usize, usize)> {
        let ix0 = (((bb[0] - self.x0) / self.cell).floor() as isize).clamp(0, self.w as isize - 1) as usize;
        let ix1 = (((bb[2] - self.x0) / self.cell).floor() as isize).clamp(0, self.w as isize - 1) as usize;
        let iy0 = (((bb[1] - self.y0) / self.cell).floor() as isize).clamp(0, self.h as isize - 1) as usize;
        let iy1 = (((bb[3] - self.y0) / self.cell).floor() as isize).clamp(0, self.h as isize - 1) as usize;
        if ix1 < ix0 || iy1 < iy0 || bb[2] < self.x0 || bb[0] > self.x0 + self.w as f64 * self.cell
            || bb[3] < self.y0 || bb[1] > self.y0 + self.h as f64 * self.cell
        {
            return None;
        }
        Some((ix0, ix1, iy0, iy1))
    }

    pub fn mark_box(&mut self, bb: [f64; 4], mask: u8) {
        let Some((ix0, ix1, iy0, iy1)) = self.grid_range(bb) else {
            return;
        };
        for iy in iy0..=iy1 {
            let row = iy * self.w;
            for ix in ix0..=ix1 {
                self.cells[row + ix] |= mask;
            }
        }
    }

    pub fn mark_line(&mut self, a: [f64; 2], b: [f64; 2], pad: f64, mask: u8) {
        let len = (b[0] - a[0]).hypot(b[1] - a[1]);
        let steps = ((len / (self.cell * 0.7)).ceil() as usize).clamp(1, 300);
        for k in 0..=steps {
            let t = k as f64 / steps as f64;
            let px = a[0] + (b[0] - a[0]) * t;
            let py = a[1] + (b[1] - a[1]) * t;
            self.mark_box([px - pad, py - pad, px + pad, py + pad], mask);
        }
    }

    pub fn mark_circle(&mut self, c: [f64; 2], r: f64, mask: u8) {
        let bb = [c[0] - r, c[1] - r, c[0] + r, c[1] + r];
        let Some((ix0, ix1, iy0, iy1)) = self.grid_range(bb) else {
            return;
        };
        let r2 = r * r;
        for iy in iy0..=iy1 {
            let cy = self.y0 + (iy as f64 + 0.5) * self.cell;
            let row = iy * self.w;
            for ix in ix0..=ix1 {
                let cx = self.x0 + (ix as f64 + 0.5) * self.cell;
                if (cx - c[0]).powi(2) + (cy - c[1]).powi(2) <= r2 {
                    self.cells[row + ix] |= mask;
                }
            }
        }
    }

    pub fn count_mask(&self, bb: [f64; 4], mask: u8) -> usize {
        let Some((ix0, ix1, iy0, iy1)) = self.grid_range(bb) else {
            return 0;
        };
        let mut cnt = 0usize;
        for iy in iy0..=iy1 {
            let row = iy * self.w;
            for ix in ix0..=ix1 {
                if (self.cells[row + ix] & mask) != 0 {
                    cnt += 1;
                }
            }
        }
        cnt
    }

    pub fn count_line_mask(&self, a: [f64; 2], b: [f64; 2], mask: u8) -> usize {
        let len = (b[0] - a[0]).hypot(b[1] - a[1]);
        let steps = ((len / self.cell).ceil() as usize).clamp(1, 200);
        let mut cnt = 0usize;
        for k in 1..steps {
            let t = k as f64 / steps as f64;
            let px = a[0] + (b[0] - a[0]) * t;
            let py = a[1] + (b[1] - a[1]) * t;
            if let Some((ix0, _, iy0, _)) = self.grid_range([px, py, px, py]) {
                if (self.cells[iy0 * self.w + ix0] & mask) != 0 {
                    cnt += 1;
                }
            }
        }
        cnt
    }

    pub fn overlaps_base_text(&self, bb: [f64; 4]) -> bool {
        self.base_text_boxes.iter().any(|&tb| boxes_overlap(bb, tb))
    }

    pub fn overlaps_drafted_text(&self, bb: [f64; 4]) -> bool {
        self.drafted_text_boxes.iter().any(|&tb| boxes_overlap(bb, tb))
    }

    pub fn overlaps_door_swing(&self, bb: [f64; 4]) -> bool {
        self.door_swing_circles.iter().any(|&(c, r)| {
            let cx = c[0].clamp(bb[0], bb[2]);
            let cy = c[1].clamp(bb[1], bb[3]);
            (c[0] - cx).powi(2) + (c[1] - cy).powi(2) <= r * r
        })
    }

    pub fn leader_crossings(&self, a: [f64; 2], b: [f64; 2], group_id: usize) -> usize {
        self.leader_segments
            .iter()
            .filter(|&&(sa, sb, gid)| gid != group_id && segments_cross(a, b, sa, sb))
            .count()
    }
}
