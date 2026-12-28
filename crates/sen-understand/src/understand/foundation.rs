//! Foundation plan (`基礎伏図` / `床下区画図`) vector analyzer for BAQOOL v2.
//!
//! Extracts:
//! - Construction method: `ベタ基礎` (column posts / open span, J=0.8) vs `布基礎` (continuous walls / 人通口, J=0.7)
//! - Column-post deductions along boundary openings & duct bottom-shielding (`top_only`)
//! - Multi-block crawlspace zones (`給気室`, `熱源室`, `床下`, excluding `玄関土間`) & outer perimeters
//! - Underfloor AC discharge 3,640 mm obstruction ray & short-circuit check
//! - BFS airflow connectivity & `布基礎` `人通口` suggestions (`600..910 mm`, `>= 455 mm` corner clearance)

use super::layers::LayerRole;
use super::plan::Plan;
use super::prim::{dist, inside, union, Flat, Shape, B, P};
use super::view::View;
use sen_core::json::{Obj, Value};
use std::collections::{HashMap, HashSet, VecDeque};

#[derive(Clone, Debug)]
pub struct ColumnPost {
    pub at: P,
    pub radius_mm: f64,
    pub width_mm: f64,
}

#[derive(Clone, Debug)]
pub struct CrawlspaceZone {
    pub no: usize,
    pub ref_id: String,
    pub name: String,
    /// `"supply" | "heat_source" | "crawlspace" | "entrance_excluded"`
    pub role: &'static str,
    pub area_m2: f64,
    pub outer_perimeter_m: f64,
    pub bbox: B,
    pub overlap_1f_rooms: Vec<(String, f64)>,
}

#[derive(Clone, Debug)]
pub struct FoundationOpening {
    pub from_zone: usize,
    pub to_zone: usize,
    pub at: P,
    pub gross_width_mm: f64,
    pub deducted_post_mm: f64,
    pub net_width_mm: f64,
    pub j_factor: f64,
    pub top_only: bool,
}

#[derive(Clone, Debug)]
pub struct AcPlacement {
    pub at: P,
    pub blow_dir_deg: f64,
    pub clearance_3640_ok: bool,
    pub clear_dist_mm: f64,
    pub obstructing_walls: Vec<String>,
    pub short_circuit_risk: bool,
    pub recommended_dir_deg: Option<f64>,
}

#[derive(Clone, Debug)]
pub struct SuggestedJintsuko {
    pub zone_a: usize,
    pub zone_b: usize,
    pub wall_ref: String,
    pub at: P,
    pub suggested_width_mm: f64,
    pub corner_clearance_mm: f64,
    pub j_factor: f64,
}

#[derive(Clone, Debug)]
pub struct ConnectivityReport {
    pub connected_zones: Vec<usize>,
    pub isolated_zones: Vec<usize>,
    pub all_connected: bool,
    pub suggested_jintsuko: Vec<SuggestedJintsuko>,
}

#[derive(Clone, Debug)]
pub struct FootingWall {
    pub a: P,
    pub b: P,
    pub thickness_mm: f64,
    pub is_exterior: bool,
    pub layer_id: String,
}

#[derive(Clone, Debug)]
pub struct FoundationAnalysis {
    /// `"beta" | "nuno" | "mixed"`
    pub method: &'static str,
    pub method_evidence: Vec<String>,
    pub outer_perimeter_m: f64,
    pub column_posts: Vec<ColumnPost>,
    pub footing_walls: Vec<FootingWall>,
    pub zones: Vec<CrawlspaceZone>,
    pub openings: Vec<FoundationOpening>,
    pub ac_placement: Option<AcPlacement>,
    pub connectivity: ConnectivityReport,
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

fn pt(p: P) -> Value {
    Value::Arr(vec![Value::from(r0(p[0])), Value::from(r0(p[1]))])
}

fn boxv(b: B) -> Value {
    Value::Arr(b.iter().map(|v| Value::from(r0(*v))).collect())
}

fn point_to_seg_dist(p: P, a: P, b: P) -> f64 {
    let vx = b[0] - a[0];
    let vy = b[1] - a[1];
    let l2 = vx * vx + vy * vy;
    if l2 <= 1e-9 {
        return dist(p, a);
    }
    let t = (((p[0] - a[0]) * vx + (p[1] - a[1]) * vy) / l2).clamp(0.0, 1.0);
    dist(p, [a[0] + t * vx, a[1] + t * vy])
}

fn ray_segment_hit(origin: P, dir_rad: f64, max_dist: f64, a: P, b: P) -> Option<f64> {
    let (dx, dy) = (dir_rad.cos(), dir_rad.sin());
    let (sx, sy) = (b[0] - a[0], b[1] - a[1]);
    let denom = dx * sy - dy * sx;
    if denom.abs() < 1e-9 {
        return None;
    }
    let qx = a[0] - origin[0];
    let qy = a[1] - origin[1];
    let t = (qx * sy - qy * sx) / denom;
    let u = (qx * dy - qy * dx) / denom;
    if (20.0..=max_dist).contains(&t) && (0.0..=1.0).contains(&u) {
        Some(t)
    } else {
        None
    }
}

fn shared_bbox_span(b1: B, b2: B, tol: f64) -> Option<(f64, P, P, P)> {
    let x_ov = b1[2].min(b2[2]) - b1[0].max(b2[0]);
    let y_ov = b1[3].min(b2[3]) - b1[1].max(b2[1]);
    if x_ov >= 450.0 {
        for &ya in &[b1[1], b1[3]] {
            for &yb in &[b2[1], b2[3]] {
                if (ya - yb).abs() <= tol {
                    let x0 = b1[0].max(b2[0]);
                    let x1 = b1[2].min(b2[2]);
                    let ym = (ya + yb) / 2.0;
                    return Some((x1 - x0, [(x0 + x1) / 2.0, ym], [x0, ym], [x1, ym]));
                }
            }
        }
    }
    if y_ov >= 450.0 {
        for &xa in &[b1[0], b1[2]] {
            for &xb in &[b2[0], b2[2]] {
                if (xa - xb).abs() <= tol {
                    let y0 = b1[1].max(b2[1]);
                    let y1 = b1[3].min(b2[3]);
                    let xm = (xa + xb) / 2.0;
                    return Some((y1 - y0, [xm, (y0 + y1) / 2.0], [xm, y0], [xm, y1]));
                }
            }
        }
    }
    None
}

fn classify_crawlspace_role(names: &[String]) -> &'static str {
    let joined = names.join(" ");
    let up = joined.to_ascii_uppercase();
    if ["玄関", "土間", "ポーチ", "外部", "ﾃﾗｽ", "テラス"]
        .iter()
        .any(|k| joined.contains(k))
    {
        "entrance_excluded"
    } else if joined.contains("給気室") || joined.contains("吸気室") {
        "supply"
    } else if joined.contains("熱源室") || joined.contains("エアコン") || up.contains("AC") {
        "heat_source"
    } else {
        "crawlspace"
    }
}

pub fn analyze_foundation(
    flat: &Flat,
    v: &View,
    roles: &[LayerRole],
    plan_res: &Plan,
) -> FoundationAnalysis {
    let role_map: HashMap<(u8, u8), &str> = roles.iter().map(|r| ((r.group, r.layer), r.role)).collect();
    let role_of = |group: u8, layer: u8| role_map.get(&(group, layer)).copied().unwrap_or("unknown");

    // 1. Detect circular / square column posts (`ベタ基礎独立基礎 φ350`, `束石`)
    let mut column_posts: Vec<ColumnPost> = Vec::new();
    for &pi in &v.prims {
        let p = &flat.prims[pi];
        match &p.shape {
            Shape::Arc { c, r, full: true, .. } if (100.0..=280.0).contains(r) => {
                if !column_posts.iter().any(|cp| dist(cp.at, *c) < 120.0) {
                    column_posts.push(ColumnPost {
                        at: *c,
                        radius_mm: *r,
                        width_mm: r0(*r * 2.0),
                    });
                }
            }
            Shape::Solid { p: quad } => {
                if let Some(qb) = super::prim::bbox(*quad) {
                    let qw = qb[2] - qb[0];
                    let qh = qb[3] - qb[1];
                    if (150.0..=450.0).contains(&qw) && (150.0..=450.0).contains(&qh) && (qw - qh).abs() < 60.0 {
                        let c = [(qb[0] + qb[2]) / 2.0, (qb[1] + qb[3]) / 2.0];
                        if !column_posts.iter().any(|cp| dist(cp.at, c) < 120.0) {
                            column_posts.push(ColumnPost {
                                at: c,
                                radius_mm: (qw + qh) / 4.0,
                                width_mm: r0((qw + qh) / 2.0),
                            });
                        }
                    }
                }
            }
            _ => {}
        }
    }

    // 2. Method classification (`ベタ基礎` vs `布基礎`)
    let mut text_beta = false;
    let mut text_nuno = false;
    let mut ac_pos_cand: Option<P> = None;
    let mut duct_segs: Vec<(P, P)> = Vec::new();
    for &pi in &v.prims {
        let p = &flat.prims[pi];
        match &p.shape {
            Shape::Text { at, end, text, .. } => {
                let up = text.to_ascii_uppercase();
                if text.contains("ベタ基礎") || text.contains("べた基礎") || text.contains("独立基礎") {
                    text_beta = true;
                }
                if text.contains("布基礎") || text.contains("人通口") {
                    text_nuno = true;
                }
                if text.contains("床下AC") || text.contains("床下エアコン") || text.contains("熱源室") || up == "AC" {
                    ac_pos_cand.get_or_insert([(at[0] + end[0]) / 2.0, (at[1] + end[1]) / 2.0]);
                }
            }
            Shape::Line { a, b } => {
                let rl = role_of(p.group, p.layer);
                if (rl == "equipment" || p.style >= 2) && dist(*a, *b) >= 400.0 {
                    duct_segs.push((*a, *b));
                }
            }
            _ => {}
        }
    }

    let interior_walls: Vec<(usize, &super::plan::Wall)> = plan_res
        .walls
        .iter()
        .enumerate()
        .filter(|(_, w)| w.exterior == Some(false) && dist(w.a, w.b) >= 400.0)
        .collect();
    let interior_wall_m: f64 = interior_walls.iter().map(|(_, w)| dist(w.a, w.b) / 1000.0).sum();

    let mut method_evidence = Vec::new();
    let method = if text_nuno && interior_wall_m >= 2.0 {
        method_evidence.push(format!("布基礎/人通口テキスト + 内部立上り壁 {:.1}m", interior_wall_m));
        "nuno"
    } else if text_beta && column_posts.len() >= 2 && interior_wall_m < 6.0 {
        method_evidence.push(format!("ベタ基礎 + 独立基礎/束石 {}箇所", column_posts.len()));
        "beta"
    } else if !column_posts.is_empty() && interior_wall_m >= 3.0 {
        method_evidence.push(format!("混在(独立基礎 {}箇所 + 内部立上り壁 {:.1}m)", column_posts.len(), interior_wall_m));
        "mixed"
    } else if interior_wall_m >= 4.0 && column_posts.is_empty() {
        method_evidence.push(format!("連続内部基礎壁 {:.1}m (人通口)", interior_wall_m));
        "nuno"
    } else {
        method_evidence.push(format!("ベタ基礎開放 ({}箇所)", column_posts.len()));
        "beta"
    };

    // 3. Crawlspace zones & exterior perimeter
    let mut zones: Vec<CrawlspaceZone> = Vec::with_capacity(plan_res.rooms.len());
    let mut global_fnd_box: Option<B> = None;
    for (ri, r) in plan_res.rooms.iter().enumerate() {
        let role = classify_crawlspace_role(&r.names);
        if role != "entrance_excluded" {
            global_fnd_box = Some(match global_fnd_box {
                Some(b) => union(b, r.bbox),
                None => r.bbox,
            });
        }
        zones.push(CrawlspaceZone {
            no: ri + 1,
            ref_id: format!("fnd:zone:{}", ri + 1),
            name: r.names.first().cloned().unwrap_or_else(|| format!("床下{}", ri + 1)),
            role,
            area_m2: r2(r.area),
            outer_perimeter_m: 0.0,
            bbox: r.bbox,
            overlap_1f_rooms: Vec::new(),
        });
    }

    // Estimate each zone's exterior perimeter by checking exterior walls near zone bbox
    let mut total_ext_perim = 0.0;
    for w in &plan_res.walls {
        if w.exterior != Some(true) {
            continue;
        }
        let wlen = dist(w.a, w.b) / 1000.0;
        let wmid = [(w.a[0] + w.b[0]) / 2.0, (w.a[1] + w.b[1]) / 2.0];
        if let Some(z) = zones.iter_mut().filter(|z| z.role != "entrance_excluded")
            .min_by(|a, b| point_to_seg_dist(wmid, [a.bbox[0], a.bbox[1]], [a.bbox[2], a.bbox[3]])
                .total_cmp(&point_to_seg_dist(wmid, [b.bbox[0], b.bbox[1]], [b.bbox[2], b.bbox[3]])))
        {
            let pad = 350.0;
            if wmid[0] >= z.bbox[0] - pad && wmid[0] <= z.bbox[2] + pad && wmid[1] >= z.bbox[1] - pad && wmid[1] <= z.bbox[3] + pad {
                z.outer_perimeter_m = r2(z.outer_perimeter_m + wlen);
                total_ext_perim += wlen;
            }
        }
    }
    if total_ext_perim <= 4.0 {
        if let Some(gb) = global_fnd_box {
            total_ext_perim = 2.0 * ((gb[2] - gb[0]) + (gb[3] - gb[1])) / 1000.0;
        }
    }

    // 4. Foundation openings from plan openings + wide open spans (for ベタ基礎 > 3.7m spans)
    let mut openings: Vec<FoundationOpening> = Vec::new();
    let mut pair_seen: HashSet<(usize, usize)> = HashSet::new();

    for o in &plan_res.openings {
        if o.exterior {
            continue;
        }
        let [Some(ra), Some(rb)] = o.sides else { continue };
        if ra == rb || zones[ra].role == "entrance_excluded" || zones[rb].role == "entrance_excluded" {
            continue;
        }
        let post_ded: f64 = column_posts
            .iter()
            .filter(|cp| dist(cp.at, o.at) <= o.width * 0.55 + cp.radius_mm)
            .map(|cp| cp.width_mm)
            .sum();
        let net_w = (o.width - post_ded).max(0.0);
        let top_only = duct_segs.iter().any(|&(da, db)| point_to_seg_dist(o.at, da, db) <= 280.0);
        let is_supply_link = zones[ra].role == "supply" || zones[rb].role == "supply";
        let j_fac = if method == "beta" && !is_supply_link { 0.8 } else { 0.7 };
        let key = (ra.min(rb), ra.max(rb));
        pair_seen.insert(key);
        openings.push(FoundationOpening {
            from_zone: ra + 1,
            to_zone: rb + 1,
            at: o.at,
            gross_width_mm: r0(o.width),
            deducted_post_mm: r0(post_ded),
            net_width_mm: r0(net_w),
            j_factor: j_fac,
            top_only,
        });
    }

    // Check shared zone borders with no footing wall (e.g. wide ベタ基礎 spans > 3700 mm)
    for i in 0..zones.len() {
        if zones[i].role == "entrance_excluded" {
            continue;
        }
        for j in (i + 1)..zones.len() {
            if zones[j].role == "entrance_excluded" || pair_seen.contains(&(i, j)) {
                continue;
            }
            let Some((span, mid, sa, sb)) = shared_bbox_span(zones[i].bbox, zones[j].bbox, 320.0) else {
                continue;
            };
            let wall_cov: f64 = interior_walls
                .iter()
                .filter(|(_, w)| point_to_seg_dist(mid, w.a, w.b) <= 300.0)
                .map(|(_, w)| {
                    if (sa[1] - sb[1]).abs() <= 50.0 {
                        (w.a[0].max(w.b[0]).min(sb[0]) - w.a[0].min(w.b[0]).max(sa[0])).max(0.0)
                    } else {
                        (w.a[1].max(w.b[1]).min(sb[1]) - w.a[1].min(w.b[1]).max(sa[1])).max(0.0)
                    }
                })
                .sum();
            if wall_cov < span * 0.4 {
                let post_ded: f64 = column_posts
                    .iter()
                    .filter(|cp| point_to_seg_dist(cp.at, sa, sb) <= 280.0)
                    .map(|cp| cp.width_mm)
                    .sum();
                let gross = (span - wall_cov).max(0.0);
                let net_w = (gross - post_ded).max(0.0);
                if net_w >= 300.0 {
                    let is_sup = zones[i].role == "supply" || zones[j].role == "supply";
                    pair_seen.insert((i, j));
                    openings.push(FoundationOpening {
                        from_zone: i + 1,
                        to_zone: j + 1,
                        at: mid,
                        gross_width_mm: r0(gross),
                        deducted_post_mm: r0(post_ded),
                        net_width_mm: r0(net_w),
                        j_factor: if method == "beta" && !is_sup { 0.8 } else { 0.7 },
                        top_only: duct_segs.iter().any(|&(da, db)| point_to_seg_dist(mid, da, db) <= 280.0),
                    });
                }
            }
        }
    }

    // 5. AC 3,640 mm ray clearance check & short-circuit detection
    let hs_zone = zones.iter().find(|z| z.role == "heat_source");
    let sup_zone = zones.iter().find(|z| z.role == "supply");
    let ac_at = ac_pos_cand.or_else(|| hs_zone.map(|z| [(z.bbox[0] + z.bbox[2]) / 2.0, (z.bbox[1] + z.bbox[3]) / 2.0]));
    let ac_placement = ac_at.map(|origin| {
        // Default blow direction points toward largest crawlspace zone centroid (else -Y / +X)
        let target_z = zones
            .iter()
            .filter(|z| z.role == "crawlspace")
            .max_by(|a, b| a.area_m2.total_cmp(&b.area_m2));
        let blow_deg = if let Some(tz) = target_z {
            let tcen = [(tz.bbox[0] + tz.bbox[2]) / 2.0, (tz.bbox[1] + tz.bbox[3]) / 2.0];
            let deg = (tcen[1] - origin[1]).atan2(tcen[0] - origin[0]).to_degrees();
            // Snap to nearest 45 deg for clean architectural blow vector
            (deg / 45.0).round() * 45.0
        } else {
            0.0
        };

        let check_dir = |deg: f64| -> (f64, Vec<String>, bool) {
            let mut min_hit = 3640.0f64;
            let mut hits: Vec<String> = Vec::new();
            for off in [-12.0, 0.0, 12.0] {
                let rad = (deg + off).to_radians();
                for &(wi, w) in &interior_walls {
                    if let Some(d_hit) = ray_segment_hit(origin, rad, 3640.0, w.a, w.b) {
                        min_hit = min_hit.min(d_hit);
                        let wref = format!("fnd:wall:{}", wi + 1);
                        if !hits.contains(&wref) {
                            hits.push(wref);
                        }
                    }
                }
            }
            let sc = if let Some(sz) = sup_zone {
                let mid_pt = [
                    origin[0] + 1500.0 * deg.to_radians().cos(),
                    origin[1] + 1500.0 * deg.to_radians().sin(),
                ];
                inside(sz.bbox, mid_pt)
            } else {
                false
            };
            (min_hit, hits, sc)
        };

        let (clear_d, obs_walls, sc_risk) = check_dir(blow_deg);
        let ok = obs_walls.is_empty();
        let rec_dir = if !ok {
            [0.0, 90.0, 180.0, 270.0]
                .into_iter()
                .map(|d| (d, check_dir(d)))
                .filter(|(_, (_, h, sc))| h.is_empty() && !*sc)
                .max_by(|a, b| a.1.0.total_cmp(&b.1.0))
                .map(|(d, _)| d)
        } else {
            None
        };

        AcPlacement {
            at: origin,
            blow_dir_deg: ((blow_deg % 360.0) + 360.0) % 360.0,
            clearance_3640_ok: ok,
            clear_dist_mm: r0(clear_d),
            obstructing_walls: obs_walls,
            short_circuit_risk: sc_risk,
            recommended_dir_deg: rec_dir,
        }
    });

    // 6. BFS connectivity across non-excluded zones & `布基礎` `人通口` suggestion (>= 455mm corner clearance)
    let active_nos: Vec<usize> = zones
        .iter()
        .filter(|z| z.role != "entrance_excluded")
        .map(|z| z.no)
        .collect();
    let mut adj: HashMap<usize, Vec<usize>> = HashMap::new();
    for o in &openings {
        if o.net_width_mm >= 300.0 {
            adj.entry(o.from_zone).or_default().push(o.to_zone);
            adj.entry(o.to_zone).or_default().push(o.from_zone);
        }
    }
    let start_no = zones
        .iter()
        .find(|z| z.role == "heat_source")
        .or_else(|| zones.iter().find(|z| z.role == "supply"))
        .or_else(|| zones.iter().find(|z| z.role != "entrance_excluded"))
        .map(|z| z.no);

    let mut visited: HashSet<usize> = HashSet::new();
    if let Some(st) = start_no {
        let mut q = VecDeque::new();
        visited.insert(st);
        q.push_back(st);
        while let Some(cur) = q.pop_front() {
            if let Some(nbs) = adj.get(&cur) {
                for &nx in nbs {
                    if visited.insert(nx) {
                        q.push_back(nx);
                    }
                }
            }
        }
    }

    let mut connected_zones: Vec<usize> = active_nos.iter().copied().filter(|n| visited.contains(n)).collect();
    let mut isolated_zones: Vec<usize> = active_nos.iter().copied().filter(|n| !visited.contains(n)).collect();
    connected_zones.sort_unstable();
    isolated_zones.sort_unstable();

    let mut suggested_jintsuko: Vec<SuggestedJintsuko> = Vec::new();
    for &iso in &isolated_zones {
        let iz = &zones[iso - 1];
        for &conn in &connected_zones {
            let cz = &zones[conn - 1];
            let Some((span, mid, _, _)) = shared_bbox_span(iz.bbox, cz.bbox, 350.0) else {
                continue;
            };
            // Verify corner clearance >= 455 mm on both sides (total wall span >= 1510 mm for min 600 mm opening)
            if span >= 1510.0 {
                let avail = span - 910.0;
                let width = avail.clamp(600.0, 910.0).min(750.0);
                let corner_clr = (span - width) * 0.5;
                let wall_ref = interior_walls
                    .iter()
                    .min_by(|a, b| point_to_seg_dist(mid, a.1.a, a.1.b).total_cmp(&point_to_seg_dist(mid, b.1.a, b.1.b)))
                    .map(|(wi, _)| format!("fnd:wall:{}", wi + 1))
                    .unwrap_or_else(|| "fnd:wall:shared".to_owned());
                suggested_jintsuko.push(SuggestedJintsuko {
                    zone_a: conn,
                    zone_b: iso,
                    wall_ref,
                    at: mid,
                    suggested_width_mm: r0(width),
                    corner_clearance_mm: r0(corner_clr),
                    j_factor: 0.7,
                });
                break;
            }
        }
    }

    let connectivity = ConnectivityReport {
        connected_zones,
        isolated_zones: isolated_zones.clone(),
        all_connected: isolated_zones.is_empty(),
        suggested_jintsuko,
    };

    let ortho_wall_count = plan_res
        .walls
        .iter()
        .filter(|w| {
            let len = dist(w.a, w.b);
            len >= 250.0 && ((w.b[0] - w.a[0]).abs() <= 20.0 || (w.b[1] - w.a[1]).abs() <= 20.0)
        })
        .count();
    let total_long_walls = plan_res.walls.iter().filter(|w| dist(w.a, w.b) >= 250.0).count();
    let mostly_ortho = total_long_walls > 0 && ortho_wall_count * 10 > total_long_walls * 6;

    let footing_walls: Vec<FootingWall> = plan_res
        .walls
        .iter()
        .filter(|w| {
            let len = dist(w.a, w.b);
            if len < 250.0 {
                return false;
            }
            let on_hatch = w
                .faces
                .first()
                .and_then(|&fi| flat.prims.get(fi))
                .is_some_and(|p| role_of(p.group, p.layer) == "hatch");
            if on_hatch {
                return false;
            }
            let dx = (w.b[0] - w.a[0]).abs();
            let dy = (w.b[1] - w.a[1]).abs();
            let is_diag45 = mostly_ortho && dx > 20.0 && dy > 20.0 && (dx - dy).abs() <= 0.15 * len;
            !is_diag45
        })
        .map(|w| {
            let layer_id = w
                .faces
                .first()
                .and_then(|&fi| flat.prims.get(fi))
                .map(|p| p.layer_id())
                .unwrap_or_default();
            FootingWall {
                a: w.a,
                b: w.b,
                thickness_mm: r0(w.thickness),
                is_exterior: w.exterior == Some(true),
                layer_id,
            }
        })
        .collect();

    FoundationAnalysis {
        method,
        method_evidence,
        outer_perimeter_m: r2(total_ext_perim),
        column_posts,
        footing_walls,
        zones,
        openings,
        ac_placement,
        connectivity,
    }
}

impl FoundationAnalysis {
    pub fn shift(&mut self, dx: f64, dy: f64) {
        let sb = |b: &mut B| {
            b[0] += dx;
            b[1] += dy;
            b[2] += dx;
            b[3] += dy;
        };
        for cp in &mut self.column_posts {
            cp.at[0] += dx;
            cp.at[1] += dy;
        }
        for fw in &mut self.footing_walls {
            fw.a[0] += dx;
            fw.a[1] += dy;
            fw.b[0] += dx;
            fw.b[1] += dy;
        }
        for z in &mut self.zones {
            sb(&mut z.bbox);
        }
        for o in &mut self.openings {
            o.at[0] += dx;
            o.at[1] += dy;
        }
        if let Some(ac) = &mut self.ac_placement {
            ac.at[0] += dx;
            ac.at[1] += dy;
        }
        for sj in &mut self.connectivity.suggested_jintsuko {
            sj.at[0] += dx;
            sj.at[1] += dy;
        }
    }

    pub fn to_json(&self) -> Value {
        let posts_v: Vec<Value> = self
            .column_posts
            .iter()
            .map(|c| {
                Obj::new()
                    .with("at", pt(c.at))
                    .with("radiusMm", r0(c.radius_mm))
                    .with("widthMm", r0(c.width_mm))
                    .into()
            })
            .collect();
        let zones_v: Vec<Value> = self
            .zones
            .iter()
            .map(|z| {
                let ovs: Vec<Value> = z
                    .overlap_1f_rooms
                    .iter()
                    .map(|(rr, am2)| Obj::new().with("roomRef", rr.as_str()).with("areaM2", r2(*am2)).into())
                    .collect();
                Obj::new()
                    .with("no", z.no)
                    .with("ref", z.ref_id.as_str())
                    .with("name", z.name.as_str())
                    .with("role", z.role)
                    .with("areaM2", z.area_m2)
                    .with("outerPerimeterM", z.outer_perimeter_m)
                    .with("bbox", boxv(z.bbox))
                    .with("overlap1FRooms", ovs)
                    .into()
            })
            .collect();
        let ops_v: Vec<Value> = self
            .openings
            .iter()
            .map(|o| {
                Obj::new()
                    .with("fromZone", o.from_zone)
                    .with("toZone", o.to_zone)
                    .with("at", pt(o.at))
                    .with("grossWidthMm", o.gross_width_mm)
                    .with("deductedPostMm", o.deducted_post_mm)
                    .with("netWidthMm", o.net_width_mm)
                    .with("jFactor", r3(o.j_factor))
                    .with("topOnly", o.top_only)
                    .into()
            })
            .collect();
        let ac_v = match &self.ac_placement {
            Some(ac) => Obj::new()
                .with("at", pt(ac.at))
                .with("blowDirDeg", r0(ac.blow_dir_deg))
                .with("clearance3640Ok", ac.clearance_3640_ok)
                .with("clearDistMm", ac.clear_dist_mm)
                .with(
                    "obstructingWalls",
                    Value::Arr(ac.obstructing_walls.iter().map(|s| Value::from(s.as_str())).collect()),
                )
                .with("shortCircuitRisk", ac.short_circuit_risk)
                .with("recommendedDirDeg", ac.recommended_dir_deg.map(r0))
                .into(),
            None => Value::Null,
        };
        let sug_v: Vec<Value> = self
            .connectivity
            .suggested_jintsuko
            .iter()
            .map(|s| {
                Obj::new()
                    .with("zoneA", s.zone_a)
                    .with("zoneB", s.zone_b)
                    .with("wallRef", s.wall_ref.as_str())
                    .with("at", pt(s.at))
                    .with("suggestedWidthMm", s.suggested_width_mm)
                    .with("cornerClearanceMm", s.corner_clearance_mm)
                    .with("jFactor", r3(s.j_factor))
                    .into()
            })
            .collect();
        let conn_v = Obj::new()
            .with(
                "connectedZones",
                Value::Arr(self.connectivity.connected_zones.iter().map(|n| Value::from(*n)).collect()),
            )
            .with(
                "isolatedZones",
                Value::Arr(self.connectivity.isolated_zones.iter().map(|n| Value::from(*n)).collect()),
            )
            .with("allConnected", self.connectivity.all_connected)
            .with("suggestedJintsuko", sug_v);

        let footing_v: Vec<Value> = self
            .footing_walls
            .iter()
            .map(|fw| {
                Obj::new()
                    .with("a", pt(fw.a))
                    .with("b", pt(fw.b))
                    .with("thicknessMm", r0(fw.thickness_mm))
                    .with("isExterior", fw.is_exterior)
                    .with("layerId", fw.layer_id.as_str())
                    .into()
            })
            .collect();

        Obj::new()
            .with("method", self.method)
            .with(
                "methodEvidence",
                Value::Arr(self.method_evidence.iter().map(|s| Value::from(s.as_str())).collect()),
            )
            .with("outerPerimeterM", self.outer_perimeter_m)
            .with("columnPosts", posts_v)
            .with("footingWalls", footing_v)
            .with("zones", zones_v)
            .with("openings", ops_v)
            .with("acPlacement", ac_v)
            .with("connectivity", conn_v)
            .into()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn ray_intersection_and_shared_span_work_for_3640_ac_check() {
        // Wall blocking ray at 1,800 mm along +X
        let hit = ray_segment_hit([1000.0, 1000.0], 0.0, 3640.0, [2800.0, 0.0], [2800.0, 2000.0]);
        assert!((hit.unwrap() - 1800.0).abs() < 1e-6);

        // Wall beyond 3,640 mm -> None (clearance OK)
        let far = ray_segment_hit([1000.0, 1000.0], 0.0, 3640.0, [5000.0, 0.0], [5000.0, 2000.0]);
        assert!(far.is_none());

        // Shared span >= 1510 mm allows 750 mm opening with >= 455 mm corner clearance
        let b1 = [0.0, 0.0, 3640.0, 3640.0];
        let b2 = [3790.0, 0.0, 7280.0, 3640.0];
        let (span, mid, _, _) = shared_bbox_span(b1, b2, 300.0).unwrap();
        assert!((span - 3640.0).abs() < 1e-6);
        assert!((mid[0] - 3715.0).abs() < 1e-6);
    }
}
