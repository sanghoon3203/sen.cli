//! What each layer of a view is for. Three sources, in this order: the layer's own name, what is drawn on it, and the
//! office layer convention for the view's drawing type (knowledge/office-drafting-rules*.json). The answer says which
//! source decided, so a wrong guess can be traced.

use super::prim::{Flat, Shape};
use super::view::View;
use std::collections::BTreeMap;

pub struct LayerRole {
    pub group: u8,
    pub layer: u8,
    pub name: String,
    pub role: &'static str,
    /// "name" | "content" | "convention" | "none"
    pub source: &'static str,
    pub convention: Option<&'static str>,
    pub count: usize,
    pub kinds: BTreeMap<&'static str, usize>,
    /// share of the layer that is a repeated pattern (diagonal hatch lines, insulation coil arcs)
    pub pattern: f64,
}

const NAMES: &[(&str, &[&str])] = &[
    ("frame", &["図枠", "表題", "タイトル"]),
    ("grid", &["通り芯", "通芯", "通り心", "基準線", "グリッド", "グリット"]),
    ("dimension", &["寸法"]),
    ("text", &["文字", "室名", "注記"]),
    ("insulation", &["ネオマ", "eps", "グラスウール", "断熱", "gw"]),
    ("window", &["窓", "サッシ"]),
    ("door", &["ドア", "引戸", "扉"]),
    ("openings", &["建具", "開口", "人通口"]),
    ("hatch", &["ハッチ", "目地", "タイル", "斜線"]),
    ("fill", &["色塗", "塗潰", "ベタ"]),
    ("furniture", &["家具"]),
    ("equipment", &["設備", "住設", "ガラリ", "機器", "記号", "衛生", "電気", "換気", "空調", "プロット", "火報", "点検口"]),
    ("aux", &["補助", "下書"]),
    ("column", &["柱", "スタッド", "荷重点"]),
    ("structure", &["梁", "基礎", "土台", "構造", "布"]),
    ("wall", &["壁", "躯体", "間仕切", "仕上げ", "区画線", "内部造作"]),
    ("roof", &["屋根", "庇", "下屋", "外部造作"]),
    ("stair", &["階段"]),
    ("site", &["敷地", "道路", "外構", "境界"]),
    ("other", &["その他"]),
];

/// The role a layer name states. Jw_cad's default names ("1-3レイヤ") and list-like names say nothing.
pub fn role_of_name(name: &str) -> Option<&'static str> {
    let n = sen_core::roles::norm(name);
    if n.is_empty() || n.matches(',').count() >= 3 || n.ends_with("レイヤ") { return None; }
    if n == "枠" { return Some("frame"); }
    NAMES.iter().find(|(_, words)| words.iter().any(|w| n.contains(w))).map(|x| x.0)
}

/// The office convention: layer number -> role, per drawing type.
pub fn convention(kind: &str, layer: u8) -> Option<&'static str> {
    let t: &[(u8, &str)] = match kind {
        "plan" => &[(0, "aux-grid"), (1, "wall-face"), (2, "column"), (3, "wall-core"), (4, "exterior-layers"), (5, "openings"), (6, "equipment"), (7, "furniture"),
            (8, "hatch"), (9, "symbols"), (10, "grid-and-insulation"), (11, "fill"), (12, "added-insulation"), (13, "text"), (14, "dimension"), (15, "aux")],
        "section" | "detail" => &[(0, "ground-line"), (1, "structure"), (2, "cut-members"), (3, "floor-finish"), (4, "openings"), (6, "equipment"), (7, "seen-beyond"),
            (8, "hatch"), (10, "insulation"), (11, "fill"), (12, "added-insulation"), (13, "text"), (14, "dimension"), (15, "aux")],
        "elevation" => &[(0, "level-lines"), (1, "outline"), (2, "hidden-members"), (3, "corner-trim"), (5, "openings"), (6, "equipment"), (8, "hatch"),
            (9, "slope-mark"), (11, "fill"), (13, "text"), (14, "dimension"), (15, "aux")],
        "foundation" => &[(0, "grid"), (1, "riser"), (2, "ground-beam"), (3, "floor-post"), (4, "anchor-bolt"), (5, "crawl-opening"), (6, "slab-mark"),
            (7, "inspection-hatch"), (8, "hatch"), (10, "grid-bubbles"), (11, "fill"), (13, "text"), (14, "dimension"), (15, "aux")],
        "site" => &[(0, "boundary"), (1, "building"), (2, "roof-plan"), (3, "road"), (4, "parking"), (5, "exterior-works"), (6, "fire-line"), (8, "hatch"),
            (9, "north"), (11, "fill"), (13, "text"), (14, "dimension"), (15, "aux")],
        _ => &[(11, "fill"), (13, "text"), (14, "dimension"), (15, "aux")],
    };
    t.iter().find(|x| x.0 == layer).map(|x| x.1)
}

pub fn roles(flat: &Flat, v: &View, layer_name: &dyn Fn(u8, u8) -> String) -> Vec<LayerRole> {
    struct Acc { count: usize, kinds: BTreeMap<&'static str, usize>, aux: usize, pattern: usize }
    // Determine one representative drawing kind per group (largest confident part) so secondary
    // legend fragments in the same group never overwrite a layer's role (e.g. `4:0` walls -> `hatch`).
    let mut group_kind: BTreeMap<u8, (usize, &'static str)> = BTreeMap::new();
    for part in &v.parts {
        if part.kind != "unknown" && part.confidence >= 0.5 {
            let entry = group_kind.entry(part.group).or_insert((0, v.kind));
            if part.prims.len() >= entry.0 {
                *entry = (part.prims.len(), part.kind);
            }
        }
    }
    let mut acc: BTreeMap<(u8, u8), Acc> = BTreeMap::new();
    for part in &v.parts {
        for &i in &part.prims {
            let p = &flat.prims[i];
            let a = acc.entry((part.group, p.layer)).or_insert(Acc { count: 0, kinds: BTreeMap::new(), aux: 0, pattern: 0 });
            a.count += 1;
            *a.kinds.entry(p.kind()).or_default() += 1;
            if p.style == 9 || p.color == 9 { a.aux += 1; }
            match &p.shape {
                Shape::Line { a: s, b: e } => { let (dx, dy) = ((e[0] - s[0]).abs(), (e[1] - s[1]).abs()); let n = dx.hypot(dy); if n > 1.0 && dx > n * 0.05 && dy > n * 0.05 { a.pattern += 1; } }
                Shape::Arc { r, .. } if *r < 60.0 => a.pattern += 1,
                _ => {}
            }
        }
    }
    let mut out = Vec::new();
    for ((group, layer), a) in acc {
        let kind = group_kind.get(&group).map(|x| x.1).unwrap_or(v.kind);
        let name = layer_name(group, layer);
        let n = a.count.max(1) as f64;
        let k = |x: &str| *a.kinds.get(x).unwrap_or(&0) as f64;
        let pattern = a.pattern as f64 / n;
        let content: Option<&'static str> = if k("dimension") >= 3.0 { Some("dimension") }
            else if k("text") / n >= 0.6 { Some("text") }
            else if k("solid") / n >= 0.6 { Some("fill") }
            else if a.aux as f64 / n >= 0.7 { Some("aux") }
            else if (pattern >= 0.7 && a.count >= 50) || (pattern >= 0.65 && a.count >= 20 && (sen_core::roles::norm(&name).contains("スラブ") || name.contains("土間"))) { Some("hatch") }
            else { None };
        let conv = if kind == "sheet" {
            None
        } else {
            match convention(kind, layer) {
                // In Jw_cad, layer 0 (`3:0`, `4:0`) is the default active layer of each group and frequently holds
                // the main solid architectural walls alongside color-9 aux lines. Do not ban it as `aux-grid` when dense.
                Some("aux-grid") if a.count.saturating_sub(a.aux) >= 80 && pattern < 0.45 => Some("wall-core"),
                Some("grid") if kind == "foundation" && a.count.saturating_sub(a.aux) >= 80 && pattern < 0.45 => Some("riser"),
                other => other,
            }
        };
        let (role, source) = if kind == "sheet" { ("frame", "content") }
            else if let Some(r) = role_of_name(&name) { (r, "name") }
            else if let Some(r) = content { (r, "content") }
            else if let Some(r) = conv { (r, "convention") }
            else { ("unknown", "none") };
        out.push(LayerRole { group, layer, name, role, source, convention: conv, count: a.count, kinds: a.kinds, pattern: (pattern * 100.0).round() / 100.0 });
    }
    out
}
