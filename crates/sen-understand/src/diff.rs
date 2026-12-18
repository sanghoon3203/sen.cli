//! Fast, lossless CAD diff miner (`sen diff before after`) and single-file overlay audit
//! (`sen diff --overlay file`) extracting quantitative human-readability drafting rules.

use crate::understand::{self, prim};
use sen_codec::record::Rec;
use sen_codec::{decode, Doc, Entity};
use sen_core::error::{fail_with, R};
use sen_core::fsx::sha256_hex;
use sen_core::json::{Obj, Value};
use std::collections::{BTreeMap, HashMap, HashSet};

fn r1(v: f64) -> f64 {
    (v * 10.0).round() / 10.0
}

fn r2(v: f64) -> f64 {
    (v * 100.0).round() / 100.0
}

fn q05(v: f64) -> i64 {
    if v.is_finite() {
        (v * 2.0).round().clamp(-1e12, 1e12) as i64
    } else {
        i64::MIN
    }
}

fn entity_sig(doc: &Doc, e: &Entity) -> String {
    let b = e.rec.base();
    let sc = {
        let s = doc.header.scale(b.glayer as usize);
        if s.is_finite() && s > 0.0 { s } else { 1.0 }
    };
    let g = e.layer();
    match &e.rec {
        Rec::Sen(s) => {
            let a = [q05(s.start[0] * sc), q05(s.start[1] * sc)];
            let z = [q05(s.end[0] * sc), q05(s.end[1] * sc)];
            let (p0, p1) = if a <= z { (a, z) } else { (z, a) };
            format!("L|{}|{}|{}|{:?}|{:?}", g, b.pen_color, b.pen_style, p0, p1)
        }
        Rec::Enko(a) => format!(
            "A|{}|{}|{}|{:?}|{}|{}|{}",
            g,
            b.pen_color,
            b.pen_style,
            [q05(a.center[0] * sc), q05(a.center[1] * sc)],
            q05(a.radius * sc),
            q05(a.start * 100.0),
            if a.full != 0 { 3600 } else { q05(a.sweep * 100.0) }
        ),
        Rec::Moji(t) => format!(
            "T|{}|{}|{}|{}|{}",
            g,
            b.pen_color,
            q05(t.start[0] * sc),
            q05(t.start[1] * sc),
            prim::fold(&t.text.text)
        ),
        Rec::Ten(t) => format!(
            "P|{}|{}|{}|{}",
            g,
            b.pen_color,
            q05(t.at[0] * sc),
            q05(t.at[1] * sc)
        ),
        Rec::Solid(s) => format!(
            "S|{}|{}|{}|{}|{}|{}",
            g,
            b.pen_color,
            q05(s.p[0][0] * sc),
            q05(s.p[0][1] * sc),
            q05(s.p[2][0] * sc),
            q05(s.p[2][1] * sc)
        ),
        Rec::Sunpou(d) => format!(
            "D|{}|{}|{}|{}|{}",
            g,
            b.pen_color,
            q05(d.sen.start[0] * sc),
            q05(d.sen.start[1] * sc),
            prim::fold(&d.moji.text.text)
        ),
        Rec::Block(k) => format!(
            "B|{}|{}|{}|{}|{}",
            g,
            k.number,
            q05(k.at[0] * sc),
            q05(k.at[1] * sc),
            q05(k.rotation * 100.0)
        ),
        Rec::List(l) => format!("I|{}|{}", l.number, prim::fold(&l.name.text)),
    }
}

fn is_vent_keyword(text: &str) -> bool {
    let f = prim::fold(text);
    [
        "ガラリ",
        "ｶﾞﾗﾘ",
        "換気",
        "ﾊﾟｲﾌﾟﾌｧﾝ",
        "パイプファン",
        "給気",
        "排気",
        "ふかし",
        "ﾌｶｼ",
        "ダクト",
        "ﾀﾞｸﾄ",
        "リタン",
        "ﾘﾀﾝ",
        "FY-",
        "UF-",
        "YV-",
        "VB-",
    ]
    .iter()
    .any(|k| f.contains(k))
}

fn classify_equip_category(text: &str) -> Option<&'static str> {
    let f = prim::fold(text);
    if f.contains("床ガラリ") || f.contains("床ｶﾞﾗﾘ") {
        Some("floor_grille")
    } else if f.contains("リタン") || f.contains("ﾘﾀﾝ") {
        Some("return_grille")
    } else if f.contains("通気ガラリ") || f.contains("通気ｶﾞﾗﾘ") || f.contains("通気") {
        Some("vent_grille")
    } else if f.contains("パイプファン") || f.contains("ﾊﾟｲﾌﾟﾌｧﾝ") || f.contains("FY-") || f.contains("UF-") {
        Some("pipe_fan")
    } else if f.contains("給気") {
        Some("supply_vent")
    } else if f.contains("排気") {
        Some("exhaust_grill")
    } else if f.contains("ふかし") || f.contains("ﾌｶｼ") {
        Some("furring_wall")
    } else if f.contains("暖房") || f.contains("PH") || f.contains("床下") {
        Some("heating_or_underfloor")
    } else {
        None
    }
}

fn median(vals: &mut [f64]) -> Option<f64> {
    if vals.is_empty() {
        return None;
    }
    vals.sort_by(|a, b| a.total_cmp(b));
    let n = vals.len();
    Some(if n % 2 == 1 { vals[n / 2] } else { (vals[n / 2 - 1] + vals[n / 2]) / 2.0 })
}

fn box_overlaps(a: [f64; 4], b: [f64; 4]) -> bool {
    a[0] < b[2] && a[2] > b[0] && a[1] < b[3] && a[3] > b[1]
}

struct GeomPrim {
    bbox: [f64; 4],
    is_line: bool,
    ang_deg: Option<f64>,
    len_mm: f64,
    is_diag45: bool,
}

fn uf_find(parent: &mut [usize], mut i: usize) -> usize {
    while parent[i] != i {
        parent[i] = parent[parent[i]];
        i = parent[i];
    }
    i
}

fn extract_grammar(
    doc: &Doc,
    overlay_indices: &[usize],
    recognized_walls: &[([f64; 2], [f64; 2])],
    plan_model_box: Option<[f64; 4]>,
) -> Value {
    let mut prims: Vec<GeomPrim> = Vec::new();
    let mut circ_vents = 0usize;
    let mut solid_lens: Vec<f64> = Vec::new();
    let mut solid_wids: Vec<f64> = Vec::new();
    let mut h_lines: Vec<([f64; 4], f64)> = Vec::new();
    let mut callout_boxes: Vec<[f64; 4]> = Vec::new();

    for &idx in overlay_indices {
        let e = &doc.entities[idx];
        let b = e.rec.base();
        let sc = clean_layer_scale(doc, b.glayer as u8);
        match &e.rec {
            Rec::Sen(s) => {
                if !s.start.iter().chain(&s.end).all(|v| v.is_finite() && (v * sc).abs() <= 1e7) {
                    continue;
                }
                let ax = s.start[0] * sc;
                let ay = s.start[1] * sc;
                let bx = s.end[0] * sc;
                let by = s.end[1] * sc;
                let dx = bx - ax;
                let dy = by - ay;
                let len = dx.hypot(dy);
                if len < 1.0 {
                    continue;
                }
                let bb = [ax.min(bx), ay.min(by), ax.max(bx), ay.max(by)];
                if dy.abs() <= 3.0 && dx.abs() >= 150.0 {
                    h_lines.push((bb, (ay + by) * 0.5));
                }
                if len > 2000.0 {
                    continue;
                }
                let deg = ((dy.atan2(dx).to_degrees()) % 180.0 + 180.0) % 180.0;
                let d45 = (deg - 45.0).abs() <= 5.0 || (deg - 135.0).abs() <= 5.0;
                prims.push(GeomPrim {
                    bbox: bb,
                    is_line: true,
                    ang_deg: Some(deg),
                    len_mm: len,
                    is_diag45: d45,
                });
            }
            Rec::Enko(a) => {
                if !a.center.iter().all(|v| v.is_finite() && (v * sc).abs() <= 1e7) || !a.radius.is_finite() {
                    continue;
                }
                let r = (a.radius * sc).abs();
                if r <= 0.5 || r > 500.0 {
                    continue;
                }
                let cx = a.center[0] * sc;
                let cy = a.center[1] * sc;
                let full = a.full != 0 || (a.sweep.abs() - std::f64::consts::TAU).abs() < 0.15;
                if full && (35.0..=120.0).contains(&r) {
                    circ_vents += 1;
                }
                prims.push(GeomPrim {
                    bbox: [cx - r, cy - r, cx + r, cy + r],
                    is_line: false,
                    ang_deg: None,
                    len_mm: 0.0,
                    is_diag45: false,
                });
            }
            Rec::Solid(s) => {
                if !s.p.iter().flat_map(|q| q.iter()).all(|v| v.is_finite() && (v * sc).abs() <= 1e7) {
                    continue;
                }
                let xs = s.p.iter().map(|q| q[0] * sc);
                let ys = s.p.iter().map(|q| q[1] * sc);
                let bb = [
                    xs.clone().fold(f64::INFINITY, f64::min),
                    ys.clone().fold(f64::INFINITY, f64::min),
                    xs.fold(f64::NEG_INFINITY, f64::max),
                    ys.fold(f64::NEG_INFINITY, f64::max),
                ];
                let w = bb[2] - bb[0];
                let h = bb[3] - bb[1];
                let major = w.max(h);
                let minor = w.min(h);
                if (10.0..=300.0).contains(&major) {
                    solid_lens.push(major);
                    solid_wids.push(minor);
                }
                if major <= 400.0 {
                    prims.push(GeomPrim {
                        bbox: bb,
                        is_line: false,
                        ang_deg: None,
                        len_mm: 0.0,
                        is_diag45: false,
                    });
                }
            }
            Rec::Moji(m) => {
                let txt = prim::fold(&m.text.text);
                if !txt.starts_with('※') && !txt.starts_with('*') && txt.chars().count() >= 4 {
                    if let Some(bb) = moji_bbox_mm(m, sc) {
                        callout_boxes.push(bb);
                    }
                }
            }
            _ => {}
        }
    }

    // O(N) grid-accelerated connected component clustering with 25mm padding
    let n = prims.len();
    let mut parent: Vec<usize> = (0..n).collect();
    let pad = 25.0;
    let cell = 100.0;
    let mut grid: HashMap<(i64, i64), Vec<usize>> = HashMap::new();
    for (i, p) in prims.iter().enumerate() {
        let ix0 = ((p.bbox[0] - pad) / cell).floor() as i64;
        let ix1 = ((p.bbox[2] + pad) / cell).floor() as i64;
        let iy0 = ((p.bbox[1] - pad) / cell).floor() as i64;
        let iy1 = ((p.bbox[3] + pad) / cell).floor() as i64;
        if (ix1 - ix0 + 1) * (iy1 - iy0 + 1) > 64 {
            continue;
        }
        for ix in ix0..=ix1 {
            for iy in iy0..=iy1 {
                let bucket = grid.entry((ix, iy)).or_default();
                for &j in bucket.iter().take(24) {
                    let a = prims[i].bbox;
                    let b = prims[j].bbox;
                    if a[0] - pad <= b[2] && a[2] + pad >= b[0] && a[1] - pad <= b[3] && a[3] + pad >= b[1] {
                        let ri = uf_find(&mut parent, i);
                        let rj = uf_find(&mut parent, j);
                        if ri != rj {
                            parent[ri] = rj;
                        }
                    }
                }
                bucket.push(i);
            }
        }
    }

    let mut groups: HashMap<usize, Vec<usize>> = HashMap::new();
    for i in 0..n {
        let r = uf_find(&mut parent, i);
        groups.entry(r).or_default().push(i);
    }

    let mut slotted_grilles = 0usize;
    let mut hatched_squares = 0usize;
    let mut wall_parallel = 0usize;
    let mut wall_perp = 0usize;
    let mut wall_other = 0usize;

    for idxs in groups.values() {
        if idxs.len() < 3 {
            continue;
        }
        let mut bb = [f64::INFINITY, f64::INFINITY, f64::NEG_INFINITY, f64::NEG_INFINITY];
        let mut line_cnt = 0usize;
        let mut diag45_cnt = 0usize;
        let mut best_line: Option<(f64, f64)> = None; // (len, ang_deg)
        for &k in idxs {
            let p = &prims[k];
            bb[0] = bb[0].min(p.bbox[0]);
            bb[1] = bb[1].min(p.bbox[1]);
            bb[2] = bb[2].max(p.bbox[2]);
            bb[3] = bb[3].max(p.bbox[3]);
            if p.is_line {
                line_cnt += 1;
                if p.is_diag45 {
                    diag45_cnt += 1;
                }
                if let Some(ang) = p.ang_deg {
                    if best_line.is_none_or(|(bl, _)| p.len_mm > bl) {
                        best_line = Some((p.len_mm, ang));
                    }
                }
            }
        }
        let w = bb[2] - bb[0];
        let h = bb[3] - bb[1];
        let minor = w.min(h);
        let major = w.max(h);
        let is_slotted = line_cnt >= 4 && (85.0..=300.0).contains(&minor) && (450.0..=1150.0).contains(&major);
        if is_slotted {
            slotted_grilles += 1;
            if let (Some((_ml, sym_ang)), Some(pmb)) = (best_line, plan_model_box) {
                let cx = (bb[0] + bb[2]) * 0.5;
                let cy = (bb[1] + bb[3]) * 0.5;
                if cx >= pmb[0] && cx <= pmb[2] && cy >= pmb[1] && cy <= pmb[3] && !recognized_walls.is_empty() {
                    let mut min_d = f64::INFINITY;
                    let mut near_ang = 0.0;
                    for &(wa, wb) in recognized_walls {
                        let mx = (wa[0] + wb[0]) * 0.5;
                        let my = (wa[1] + wb[1]) * 0.5;
                        let d = (cx - mx).hypot(cy - my);
                        if d < min_d {
                            min_d = d;
                            near_ang = (((wb[1] - wa[1]).atan2(wb[0] - wa[0]).to_degrees()) % 180.0 + 180.0) % 180.0;
                        }
                    }
                    let diff = (sym_ang - near_ang).abs().min(180.0 - (sym_ang - near_ang).abs());
                    if diff <= 12.0 {
                        wall_parallel += 1;
                    } else if (diff - 90.0).abs() <= 12.0 {
                        wall_perp += 1;
                    } else {
                        wall_other += 1;
                    }
                }
            }
        }
        if line_cnt >= 6 && diag45_cnt >= 2 && (420.0..=800.0).contains(&w) && (420.0..=800.0).contains(&h) {
            hatched_squares += 1;
        }
    }

    let mut framed_count = 0usize;
    for cb in &callout_boxes {
        let th = (cb[3] - cb[1]).max(60.0);
        let nearby_h = h_lines
            .iter()
            .filter(|(lb, ly)| {
                lb[0] <= cb[2] + 300.0 && lb[2] >= cb[0] - 300.0 && *ly >= cb[1] - th * 1.5 && *ly <= cb[3] + th * 1.5
            })
            .count();
        if nearby_h >= 1 {
            framed_count += 1;
        }
    }

    let wall_measured = wall_parallel + wall_perp + wall_other;
    let med_solid_len = median(&mut solid_lens).map(r1);
    let med_solid_wid = median(&mut solid_wids).map(r1);

    Obj::new()
        .with(
            "symbolMotifs",
            Obj::new()
                .with("slottedGrilles", slotted_grilles)
                .with("hatchedSquares", hatched_squares)
                .with("circularDuctVents", circ_vents),
        )
        .with(
            "solidArrowheads",
            Obj::new()
                .with("count", solid_wids.len())
                .with("medianLengthMm", med_solid_len.map(Value::from).unwrap_or(Value::Null))
                .with("medianWidthMm", med_solid_wid.map(Value::from).unwrap_or(Value::Null)),
        )
        .with(
            "framedCallouts",
            Obj::new()
                .with("totalCallouts", callout_boxes.len())
                .with("framedCount", framed_count)
                .with(
                    "rate",
                    if !callout_boxes.is_empty() {
                        r2(framed_count as f64 / callout_boxes.len() as f64)
                    } else {
                        0.0
                    },
                ),
        )
        .with(
            "wallAlignment",
            Obj::new()
                .with("measuredCount", wall_measured)
                .with(
                    "parallelPct",
                    if wall_measured > 0 {
                        r1(wall_parallel as f64 * 100.0 / wall_measured as f64)
                    } else {
                        0.0
                    },
                )
                .with(
                    "perpendicularPct",
                    if wall_measured > 0 {
                        r1(wall_perp as f64 * 100.0 / wall_measured as f64)
                    } else {
                        0.0
                    },
                ),
        )
        .into()
}

fn moji_bbox_mm(m: &sen_codec::record::Moji, sc: f64) -> Option<[f64; 4]> {
    if !m.start[0].is_finite() || !m.start[1].is_finite() || m.start[0].abs() * sc > 1e7 || m.start[1].abs() * sc > 1e7 {
        return None;
    }
    let ax = m.start[0] * sc;
    let ay = m.start[1] * sc;
    let ex = if m.end[0].is_finite() && m.end[0].abs() * sc <= 1e7 {
        m.end[0] * sc
    } else {
        ax + (m.text.text.chars().count().max(1) as f64) * m.size_y * sc * 0.7
    };
    let ey = if m.end[1].is_finite() && m.end[1].abs() * sc <= 1e7 {
        m.end[1] * sc
    } else {
        ay
    };
    let h = (m.size_y * sc).max(10.0);
    Some([ax.min(ex), ay.min(ey), ax.max(ex), ay.max(ey) + h])
}

fn clean_layer_scale(doc: &Doc, g: u8) -> f64 {
    let s = doc.header.scale(g as usize);
    if s.is_finite() && s > 0.0 { s } else { 100.0 }
}

fn analyze_overlay_ergonomics(
    doc: &Doc,
    file_name: Option<&str>,
    base_indices: &[usize],
    overlay_indices: &[usize],
) -> Value {
    let overlay_set: HashSet<usize> = overlay_indices.iter().copied().collect();
    let model = understand::build(doc, file_name);
    let plan_view = model
        .views
        .iter()
        .find(|v| v.kind == "plan" && v.on_paper)
        .or_else(|| model.views.iter().find(|v| v.kind == "plan"))
        .or_else(|| model.views.first());
    let plan_scale = plan_view.map(|v| v.scale).filter(|s| s.is_finite() && *s > 0.0).unwrap_or_else(|| clean_layer_scale(doc, 0));

    // Plan building exterior bbox in paper mm from recognized base walls (strictly excluding overlay lines)
    let mut plan_walls_paper_box: Option<[f64; 4]> = None;
    let mut recognized_walls_mm: Vec<([f64; 2], [f64; 2])> = Vec::new();
    if let Some((pv_idx, pv)) = model
        .views
        .iter()
        .enumerate()
        .find(|(_, v)| v.kind == "plan" && v.on_paper)
        .or_else(|| model.views.iter().enumerate().find(|(_, v)| v.kind == "plan"))
        .or_else(|| model.views.iter().enumerate().next())
    {
        let pl = understand::plan::plan(&model.flat, pv, &model.roles[pv_idx]);
        if !pl.walls.is_empty() {
            recognized_walls_mm = pl.walls.iter().map(|w| (w.a, w.b)).collect();
            let wall_pts = pl
                .walls
                .iter()
                .flat_map(|w| [[w.a[0] / pv.scale, w.a[1] / pv.scale], [w.b[0] / pv.scale, w.b[1] / pv.scale]]);
            plan_walls_paper_box = prim::bbox(wall_pts);
        }
        if plan_walls_paper_box.is_none() {
            let mut wpts = Vec::new();
            for &pi in &pv.prims {
                let pr = &model.flat.prims[pi];
                if pr.group != pv.group || overlay_set.contains(&pr.ent) {
                    continue;
                }
                if let prim::Shape::Line { a, b } = pr.shape {
                    let len_mm = (a[0] - b[0]).hypot(a[1] - b[1]);
                    if len_mm >= 900.0 && a.iter().chain(&b).all(|v| v.is_finite() && v.abs() <= 1e7) {
                        wpts.push([a[0] / pv.scale, a[1] / pv.scale]);
                        wpts.push([b[0] / pv.scale, b[1] / pv.scale]);
                    }
                }
            }
            if wpts.len() >= 8 {
                plan_walls_paper_box = prim::bbox(wpts);
            }
        }
        if plan_walls_paper_box.is_none() {
            plan_walls_paper_box = Some([
                (pv.bbox[0] / plan_scale).min(pv.bbox[2] / plan_scale),
                (pv.bbox[1] / plan_scale).min(pv.bbox[3] / plan_scale),
                (pv.bbox[0] / plan_scale).max(pv.bbox[2] / plan_scale),
                (pv.bbox[1] / plan_scale).max(pv.bbox[3] / plan_scale),
            ]);
        }
    }

    // Collect base architectural text bboxes for collision check (model mm)
    let mut base_text_boxes: Vec<[f64; 4]> = Vec::new();
    for &idx in base_indices {
        let e = &doc.entities[idx];
        let b = e.rec.base();
        let sc = clean_layer_scale(doc, b.glayer as u8);
        match &e.rec {
            Rec::Moji(m) => {
                if let Some(bb) = moji_bbox_mm(m, sc) {
                    base_text_boxes.push(bb);
                }
            }
            Rec::Sunpou(d) => {
                if let Some(bb) = moji_bbox_mm(&d.moji, sc) {
                    base_text_boxes.push(bb);
                }
            }
            _ => {}
        }
    }

    // Per-layer breakdown & histograms over overlay entities
    let mut layer_map: BTreeMap<String, (usize, BTreeMap<&'static str, usize>)> = BTreeMap::new();
    let mut text_heights: BTreeMap<String, usize> = BTreeMap::new();
    let mut text_colors: BTreeMap<String, usize> = BTreeMap::new();
    let mut line_colors: BTreeMap<String, usize> = BTreeMap::new();
    let mut line_styles: BTreeMap<String, usize> = BTreeMap::new();

    let mut overlay_texts_paper: Vec<(f64, f64, f64, bool, bool)> = Vec::new(); // (x_paper, y_paper, h_paper, is_subnote, is_exterior)
    let mut leader_orth = 0usize;
    let mut leader_diag45 = 0usize;
    let mut leader_other = 0usize;
    let mut base_collisions = 0usize;
    let mut total_texts = 0usize;
    let mut ext_texts = 0usize;
    let mut line_cnt = 0usize;
    let mut arc_cnt = 0usize;
    let mut solid_cnt = 0usize;
    let mut block_cnt = 0usize;
    let mut equip_cats: HashSet<&'static str> = HashSet::new();

    for &idx in overlay_indices {
        let e = &doc.entities[idx];
        let base = e.rec.base();
        let lid = e.layer();
        let sc = clean_layer_scale(doc, base.glayer as u8);
        let kname = e.cls().kind();
        let entry = layer_map.entry(lid).or_insert_with(|| (0, BTreeMap::new()));
        entry.0 += 1;
        *entry.1.entry(kname).or_insert(0) += 1;

        match &e.rec {
            Rec::Moji(m) => {
                if !m.start[0].is_finite() || !m.start[1].is_finite() || (m.start[0] * sc).abs() > 1e7 || (m.start[1] * sc).abs() > 1e7 {
                    continue;
                }
                total_texts += 1;
                let ph = r1(m.size_y);
                *text_heights.entry(format!("{ph:.1}")).or_insert(0) += 1;
                *text_colors.entry(base.pen_color.to_string()).or_insert(0) += 1;

                // Convert to plan_scale paper coords for unified legend-column comparison
                let xp = (m.start[0] * sc) / plan_scale;
                let yp = (m.start[1] * sc) / plan_scale;
                let txt = prim::fold(&m.text.text);
                if let Some(cat) = classify_equip_category(&txt) {
                    equip_cats.insert(cat);
                }
                let is_sub = txt.starts_with('※') || txt.starts_with('*') || txt.starts_with("・");
                let is_ext = plan_walls_paper_box.is_none_or(|wb| xp < wb[0] || xp > wb[2] || yp < wb[1] || yp > wb[3]);
                if is_ext {
                    ext_texts += 1;
                }
                overlay_texts_paper.push((xp, yp, ph, is_sub, is_ext));

                if let Some(tbox) = moji_bbox_mm(m, sc) {
                    if base_text_boxes.iter().any(|&bb| box_overlaps(tbox, bb)) {
                        base_collisions += 1;
                    }
                }
            }
            Rec::Sen(s) => {
                line_cnt += 1;
                *line_colors.entry(base.pen_color.to_string()).or_insert(0) += 1;
                *line_styles.entry(base.pen_style.to_string()).or_insert(0) += 1;
                if s.start.iter().chain(&s.end).all(|v| v.is_finite() && (v * sc).abs() <= 1e7) {
                    let dx = (s.end[0] - s.start[0]) * sc / plan_scale;
                    let dy = (s.end[1] - s.start[1]) * sc / plan_scale;
                    let len_p = dx.hypot(dy);
                    if (3.0..=120.0).contains(&len_p) {
                        let deg = dy.abs().atan2(dx.abs()).to_degrees();
                        if deg <= 2.0 || deg >= 88.0 {
                            leader_orth += 1;
                        } else if (deg - 45.0).abs() <= 3.5 || (deg - 30.0).abs() <= 3.0 || (deg - 60.0).abs() <= 3.0 {
                            leader_diag45 += 1;
                        } else {
                            leader_other += 1;
                        }
                    }
                }
            }
            Rec::Enko(_) => arc_cnt += 1,
            Rec::Solid(_) => solid_cnt += 1,
            Rec::Block(_) => block_cnt += 1,
            _ => {}
        }
    }

    // Cluster legend columns by paper X (+-2.0 mm tolerance), using main exterior/column texts
    let mut xs_sorted: Vec<(f64, f64, bool)> = overlay_texts_paper
        .iter()
        .filter(|t| !t.3)
        .map(|t| (t.0, t.1, t.4))
        .collect();
    xs_sorted.sort_by(|a, b| a.0.total_cmp(&b.0));

    let mut x_clusters: Vec<(f64, Vec<f64>)> = Vec::new();
    for (xp, yp, _ext) in &xs_sorted {
        if let Some(last) = x_clusters.iter_mut().find(|c| (c.0 - *xp).abs() <= 2.0) {
            last.1.push(*yp);
        } else {
            x_clusters.push((*xp, vec![*yp]));
        }
    }

    let mut legend_columns = Vec::new();
    for (cx, mut ys) in x_clusters {
        if ys.len() < 3 {
            continue;
        }
        ys.sort_by(|a, b| b.total_cmp(a)); // top to bottom
        let mut pitches: Vec<f64> = ys
            .windows(2)
            .map(|w| (w[0] - w[1]).abs())
            .filter(|&d| (1.5..=60.0).contains(&d))
            .collect();
        let med_pitch = median(&mut pitches).map(r1);
        let right_offset = plan_walls_paper_box.map(|wb| r1(cx - wb[2]));

        // Check subnotes indented right of cx within +2..+35 paper mm & +-6 paper mm vertically
        let mut indents: Vec<f64> = overlay_texts_paper
            .iter()
            .filter(|t| t.3 && (t.0 - cx) >= 1.5 && (t.0 - cx) <= 35.0)
            .map(|t| t.0 - cx)
            .collect();
        let med_indent = median(&mut indents).map(r1);

        legend_columns.push(
            Obj::new()
                .with("xPaperMm", r1(cx))
                .with("offsetFromPlanRightPaperMm", right_offset.map(Value::from).unwrap_or(Value::Null))
                .with("count", ys.len())
                .with("medianPitchPaperMm", med_pitch.map(Value::from).unwrap_or(Value::Null))
                .with("subnoteIndentPaperMm", med_indent.map(Value::from).unwrap_or(Value::Null))
                .into(),
        );
    }

    let layers_json: Vec<Value> = layer_map
        .into_iter()
        .map(|(lid, (cnt, kinds))| {
            let mut ks = Obj::new();
            for (k, n) in kinds {
                ks.set(k, n);
            }
            let (g, l) = lid
                .split_once(':')
                .and_then(|(a, b)| Some((usize::from_str_radix(a, 16).ok()?, usize::from_str_radix(b, 16).ok()?)))
                .unwrap_or((0, 0));
            Obj::new()
                .with("id", lid.as_str())
                .with("name", doc.header.layer_name(g, l))
                .with("groupName", doc.header.group_name(g))
                .with("scale", clean_layer_scale(doc, g as u8))
                .with("count", cnt)
                .with("kinds", ks)
                .into()
        })
        .collect();

    let to_hist_obj = |m: BTreeMap<String, usize>| -> Obj {
        let mut o = Obj::new();
        for (k, v) in m {
            o.set(&k, v);
        }
        o
    };

    let tot_leaders = (leader_orth + leader_diag45 + leader_other).max(1) as f64;
    let mut cats_vec: Vec<&'static str> = equip_cats.into_iter().collect();
    cats_vec.sort_unstable();
    let plan_model_box = plan_walls_paper_box.map(|wb| [wb[0] * plan_scale, wb[1] * plan_scale, wb[2] * plan_scale, wb[3] * plan_scale]);
    let grammar_json = extract_grammar(doc, overlay_indices, &recognized_walls_mm, plan_model_box);

    Obj::new()
        .with("planScale", plan_scale)
        .with("grammar", grammar_json)
        .with(
            "planWallsPaperBox",
            plan_walls_paper_box
                .map(|b| Value::Arr(b.into_iter().map(r1).map(Value::from).collect()))
                .unwrap_or(Value::Null),
        )
        .with("overlayEntityCount", overlay_indices.len())
        .with("overlayLayers", layers_json)
        .with(
            "typography",
            Obj::new()
                .with("paperHeightsMm", to_hist_obj(text_heights))
                .with("textColors", to_hist_obj(text_colors))
                .with("lineColors", to_hist_obj(line_colors))
                .with("lineStyles", to_hist_obj(line_styles)),
        )
        .with(
            "spatialReadability",
            Obj::new()
                .with("totalOverlayTexts", total_texts)
                .with("interiorTexts", total_texts.saturating_sub(ext_texts))
                .with("exteriorMarginTexts", ext_texts)
                .with(
                    "exteriorMarginRatio",
                    if total_texts > 0 { r2(ext_texts as f64 / total_texts as f64) } else { 0.0 },
                )
                .with(
                    "baseTextCollisionPct",
                    if total_texts > 0 { r2(base_collisions as f64 * 100.0 / total_texts as f64) } else { 0.0 },
                )
                .with("legendColumns", legend_columns)
                .with(
                    "leaderLines",
                    Obj::new()
                        .with("count", leader_orth + leader_diag45 + leader_other)
                        .with("orthogonalPct", r1(leader_orth as f64 * 100.0 / tot_leaders))
                        .with("diagonalPct", r1(leader_diag45 as f64 * 100.0 / tot_leaders))
                        .with("otherPct", r1(leader_other as f64 * 100.0 / tot_leaders)),
                ),
        )
        .with(
            "symbols",
            Obj::new()
                .with("lineCount", line_cnt)
                .with("arcCount", arc_cnt)
                .with("solidFillCount", solid_cnt)
                .with("blockInstanceCount", block_cnt)
                .with(
                    "equipmentCategories",
                    cats_vec.into_iter().map(Value::from).collect::<Vec<_>>(),
                ),
        )
        .into()
}

pub fn diff_pair(
    before_bytes: &[u8],
    after_bytes: &[u8],
    before_name: Option<&str>,
    after_name: Option<&str>,
) -> R<Value> {
    let h_before = sha256_hex(before_bytes);
    let h_after = sha256_hex(after_bytes);
    let nb = sen_codec::jwc::normalize_to_jww_cow(before_bytes)?;
    let na = sen_codec::jwc::normalize_to_jww_cow(after_bytes)?;
    let doc_b = decode(&nb, None)?;
    let doc_a = decode(&na, None)?;
    if let Some(p) = &doc_b.partial {
        return fail_with("E_JWW_CODEC_PARTIAL", &p.message);
    }
    if let Some(p) = &doc_a.partial {
        return fail_with("E_JWW_CODEC_PARTIAL", &p.message);
    }

    let mut before_counts: HashMap<String, usize> = HashMap::with_capacity(doc_b.entities.len());
    for e in &doc_b.entities {
        *before_counts.entry(entity_sig(&doc_b, e)).or_insert(0) += 1;
    }

    let mut base_indices = Vec::new();
    let mut added_indices = Vec::new();
    let mut delta_by_layer: BTreeMap<String, i64> = BTreeMap::new();

    for e in &doc_b.entities {
        *delta_by_layer.entry(e.layer()).or_insert(0) -= 1;
    }
    for (idx, e) in doc_a.entities.iter().enumerate() {
        *delta_by_layer.entry(e.layer()).or_insert(0) += 1;
        let sig = entity_sig(&doc_a, e);
        if let Some(c) = before_counts.get_mut(&sig).filter(|c| **c > 0) {
            *c -= 1;
            base_indices.push(idx);
        } else {
            added_indices.push(idx);
        }
    }
    let removed_count: usize = before_counts.values().sum();

    let layer_deltas: Vec<Value> = delta_by_layer
        .into_iter()
        .filter(|(_, d)| *d != 0)
        .map(|(lid, d)| Obj::new().with("layer", lid.as_str()).with("delta", d).into())
        .collect();

    let ergonomics = analyze_overlay_ergonomics(&doc_a, after_name, &base_indices, &added_indices);
    let _ = before_name;

    Ok(Obj::new()
        .with("schema", "sen-diff/1")
        .with("mode", "pair")
        .with("beforeHash", h_before)
        .with("afterHash", h_after)
        .with("beforeEntities", doc_b.entities.len())
        .with("afterEntities", doc_a.entities.len())
        .with("unchangedEntities", base_indices.len())
        .with("addedEntities", added_indices.len())
        .with("removedEntities", removed_count)
        .with("layerDeltas", layer_deltas)
        .with("ergonomics", ergonomics)
        .into())
}

pub fn audit_overlay(bytes: &[u8], file_name: Option<&str>) -> R<Value> {
    let hash = sha256_hex(bytes);
    let norm = sen_codec::jwc::normalize_to_jww_cow(bytes)?;
    let doc = decode(&norm, None)?;
    if let Some(p) = &doc.partial {
        return fail_with("E_JWW_CODEC_PARTIAL", &p.message);
    }

    let mut vent_hits_by_layer: HashMap<String, usize> = HashMap::new();
    for e in &doc.entities {
        if let Rec::Moji(m) = &e.rec {
            if is_vent_keyword(&m.text.text) {
                *vent_hits_by_layer.entry(e.layer()).or_insert(0) += 1;
            }
        }
    }

    let mut overlay_layers: HashSet<String> = HashSet::new();
    for g in 0..16usize {
        let gname = doc.header.group_name(g);
        for l in 0..16usize {
            let lid = format!("{:X}:{:X}", g, l);
            let lname = doc.header.layer_name(g, l);
            let by_name = ["換気", "ＰＨ", "PH", "BAQOOL", "プロット", "暖房"]
                .iter()
                .any(|k| lname.contains(k) || gname.contains(k));
            let by_upper_text = g >= 10 && vent_hits_by_layer.get(&lid).copied().unwrap_or(0) >= 2;
            let is_base_arch = ["枠", "図枠", "表", "凡例", "柱", "壁", "仕上", "建具", "寸法", "通り", "ｸﾞﾘ", "グリ", "室名"]
                .iter()
                .any(|k| lname.contains(k));
            let by_any_dense_vent = !is_base_arch && vent_hits_by_layer.get(&lid).copied().unwrap_or(0) >= 2;
            if by_name || by_upper_text || by_any_dense_vent {
                overlay_layers.insert(lid);
            }
        }
    }

    let mut base_indices = Vec::new();
    let mut overlay_indices = Vec::new();
    for (idx, e) in doc.entities.iter().enumerate() {
        if overlay_layers.contains(&e.layer()) {
            overlay_indices.push(idx);
        } else {
            base_indices.push(idx);
        }
    }

    let ergonomics = analyze_overlay_ergonomics(&doc, file_name, &base_indices, &overlay_indices);

    Ok(Obj::new()
        .with("schema", "sen-diff/1")
        .with("mode", "overlay")
        .with("sourceHash", hash)
        .with("totalEntities", doc.entities.len())
        .with("baseEntities", base_indices.len())
        .with("overlayEntities", overlay_indices.len())
        .with("ergonomics", ergonomics)
        .into())
}
