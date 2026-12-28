//! Views: one JWW file is a sheet that often holds several drawings (1階平面図 beside 2階平面図, a section with a detail).
//! A view is one of them: the entities of one layer group that sit together on the paper. Each view gets a drawing type
//! with the evidence for it, so plan-only rules never run on an elevation.

use super::prim::{bbox, box_gap, union, Flat, Prim, Shape, B, P};
use std::collections::{HashMap, HashSet};

pub const TYPES: &[&str] = &["plan", "section", "elevation", "foundation", "site", "framing", "interior-elevation", "detail", "schedule", "sheet", "unknown"];

/// The share of a view drawn in one layer group. Offices put an underlay (the plan under a foundation drawing) or a
/// trade (equipment) in its own group over the same paper area; such groups are parts of one view.
pub struct Part { pub group: u8, pub prims: Vec<usize>, pub kind: &'static str, pub confidence: f64 }

pub struct View {
    /// the middle of the view lies on the paper the file prints
    pub on_paper: bool,
    /// the layer group with most of the view
    pub group: u8,
    pub scale: f64,
    /// indices into Flat::prims
    pub prims: Vec<usize>,
    pub parts: Vec<Part>,
    pub bbox: B,
    pub kind: &'static str,
    pub confidence: f64,
    pub evidence: Vec<String>,
    pub title: Option<String>,
    pub scores: Vec<(&'static str, f64)>,
}

/// Paper mm of one occupancy cell; two drawings on a sheet are further apart than this.
const CELL_PAPER: f64 = 3.0;

fn cells_of(p: &Prim, cell: f64, out: &mut Vec<(i64, i64)>) {
    let key = |q: P| ((q[0] / cell).floor() as i64, (q[1] / cell).floor() as i64);
    match &p.shape {
        Shape::Line { a, b } | Shape::Dim { a, b, .. } => {
            let n = ((a[0] - b[0]).hypot(a[1] - b[1]) / (cell * 0.5)).ceil().clamp(1.0, 4000.0) as usize;
            for k in 0..=n { let t = k as f64 / n as f64; out.push(key([a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t])); }
        }
        _ => for q in p.points() { out.push(key(q)); },
    }
}

/// Auxiliary and chain lines run across the whole sheet and would glue separate drawings together.
fn spans(p: &Prim) -> bool { matches!(p.shape, Shape::Line { .. }) && (p.style == 9 || p.color == 9 || (4..=8).contains(&p.style)) }

fn split_group(flat: &Flat, idx: &[usize], scale: f64) -> Vec<Vec<usize>> {
    let cell = CELL_PAPER * scale;
    let mut owner: HashMap<(i64, i64), usize> = HashMap::new();   // cell -> component
    let mut parent: Vec<usize> = Vec::new();
    fn root(p: &mut [usize], mut i: usize) -> usize { while p[i] != i { p[i] = p[p[i]]; i = p[i]; } i }
    let mut cells = Vec::new();
    let mut prim_cell: Vec<Option<(i64, i64)>> = Vec::with_capacity(idx.len());
    for &i in idx {
        let p = &flat.prims[i];
        if spans(p) { prim_cell.push(None); continue; }
        cells.clear();
        cells_of(p, cell, &mut cells);
        prim_cell.push(cells.first().copied());
        let mut comp: Option<usize> = None;
        for c in &cells {
            for dx in -1..=1 { for dy in -1..=1 {
                if let Some(&o) = owner.get(&(c.0 + dx, c.1 + dy)) {
                    let r = root(&mut parent, o);
                    match comp { None => comp = Some(r), Some(k) => { let k = root(&mut parent, k); if k != r { parent[r] = k; } comp = Some(k); } }
                }
            } }
        }
        let k = match comp { Some(k) => k, None => { parent.push(parent.len()); parent.len() - 1 } };
        for c in &cells { owner.entry(*c).or_insert(k); }
    }
    let mut groups: HashMap<usize, Vec<usize>> = HashMap::new();
    let mut loose = Vec::new();
    for (n, &i) in idx.iter().enumerate() {
        match prim_cell[n].and_then(|c| owner.get(&c).copied()) { Some(o) => groups.entry(root(&mut parent, o)).or_default().push(i), None => loose.push(i) }
    }
    let mut comps: Vec<(Vec<usize>, B)> = groups.into_values().filter_map(|v| bbox(v.iter().flat_map(|&i| flat.prims[i].points())).map(|b| (v, b))).collect();
    comps.sort_by_key(|a| std::cmp::Reverse(a.0.len()));
    // Small pieces (a title under its drawing, a loose note) join the nearest drawing.
    let min = (idx.len() / 50).max(4);
    let big = comps.iter().filter(|c| c.0.len() >= min).count().max(1);
    let (mut keep, small) = { let small = comps.split_off(big.min(comps.len())); (comps, small) };
    for (v, b) in small {
        let k = (0..keep.len()).min_by(|&x, &y| box_gap(keep[x].1, b).total_cmp(&box_gap(keep[y].1, b))).unwrap_or(0);
        if keep.is_empty() { keep.push((v, b)); } else { keep[k].0.extend(v); }
    }
    for i in loose {
        let p = &flat.prims[i];
        let m = p.mid();
        if let Some(lb) = bbox(p.points()) {
            let mut matched = false;
            for item in &mut keep {
                if box_gap(item.1, lb) <= 1500.0 {
                    item.0.push(i);
                    matched = true;
                }
            }
            if matched { continue; }
        }
        let k = (0..keep.len()).min_by(|&x, &y| box_gap(keep[x].1, [m[0], m[1], m[0], m[1]]).total_cmp(&box_gap(keep[y].1, [m[0], m[1], m[0], m[1]])));
        match k { Some(k) => keep[k].0.push(i), None => keep.push((vec![i], [m[0], m[1], m[0], m[1]])) }
    }
    // paper order: top row first, left to right
    keep.sort_by(|a, b| (b.1[3] / (cell * 8.0)).round().total_cmp(&(a.1[3] / (cell * 8.0)).round()).then(a.1[0].total_cmp(&b.1[0])));
    keep.into_iter().map(|mut c| { c.0.sort_unstable(); c.0 }).collect()
}

pub const ROOM_WORDS: &[&str] = &[
    "LDK", "DK", "リビング", "ダイニング", "キッチン", "洋室", "和室", "寝室", "主寝室", "子供室", "子供部屋", "書斎",
    "ファミリールーム", "フリースペース", "玄関", "ホール", "廊下", "洗面", "洗面スペース", "脱衣", "脱衣所",
    "ユーティリティー", "ユーティリティ", "浴室", "トイレ", "便所", "食品庫", "家事室", "サンルーム",
    "収納", "押入", "物入", "納戸", "SIC", "WIC", "FCL", "SCL", "クローゼット", "ファミリークローク", "シューズクローク",
    "ポーチ", "バルコニー", "ベランダ", "ルーフバルコニー", "インナーバルコニー", "フラットルーフ", "陸屋根", "ロジア", "ウッドデッキ", "アルコーブ", "テラス", "パントリー", "ランドリー", "居間", "台所", "UB",
    "吹抜", "吹き抜け", "VOID", "階段", "階段室", "ロフト", "小屋裏", "土間",
];

fn strip_mid_dots(s: &str) -> String {
    s.chars()
        .filter(|c| !matches!(c, '・' | '･' | '.' | ' ' | '\u{3000}' | '\t'))
        .collect()
}

fn has_standalone_ut(s: &str) -> bool {
    let up = s.trim().to_ascii_uppercase();
    up == "UT" || up.starts_with("UT(") || up.starts_with("UT ") || up.starts_with("UT（")
}

/// Functional thermal/spatial zone classification for room polygons.
pub fn classify_room_zone(names: &[String]) -> &'static str {
    let joined = names.join(" ");
    let compact = strip_mid_dots(&joined);
    let upper = joined.to_ascii_uppercase();
    let compact_upper = compact.to_ascii_uppercase();
    let no_upper_void = joined.replace("上部吹き抜け", "").replace("上部吹抜", "");
    let has_void_word = no_upper_void.contains("吹抜") || no_upper_void.contains("吹き抜け") || upper.contains("VOID");
    let is_habitable = ["LDK", "DK", "リビング", "ダイニング", "キッチン", "洋室", "和室", "寝室", "主寝室", "子供", "書斎", "居間", "台所", "ファミリールーム", "フリースペース", "サンルーム"]
        .iter()
        .any(|w| joined.contains(w) || upper.contains(w) || compact.contains(w) || compact_upper.contains(w));
    let is_indoor_ancillary = ["シューズクローク", "玄関", "ホール", "廊下", "収納", "トイレ", "洗面", "脱衣", "ユーティリ", "WIC", "SCL", "SIC", "納戸", "パントリー", "食品庫"]
        .iter()
        .any(|w| joined.contains(w) || upper.contains(w) || compact.contains(w) || compact_upper.contains(w));
    if has_void_word && !is_habitable {
        "void"
    } else if joined.contains("階段") && !is_habitable {
        "stair"
    } else if (joined.contains("バルコニー")
        || joined.contains("ベランダ")
        || joined.contains("フラットルーフ")
        || joined.contains("陸屋根")
        || joined.contains("ロジア")
        || joined.contains("ウッドデッキ")
        || joined.contains("アルコーブ")
        || joined.contains("テラス")
        || joined.contains("ポーチ")
        || joined.contains("風除室"))
        && !is_habitable
        && !is_indoor_ancillary
    {
        "exterior"
    } else if (joined.contains("浴室") || upper.contains("UB")) && !is_habitable {
        "bath"
    } else if is_habitable {
        "habitable"
    } else {
        "non-habitable"
    }
}
pub fn is_room_name(t: &str) -> bool {
    let trimmed = t.trim();
    let n = trimmed.chars().count();
    if !(2..=15).contains(&n) { return false; }
    // Reject directional switch/circulation notes ("ポーチへ", "リビングへ") and disclaimer annotations ("※...", "...:...")
    if trimmed.ends_with('へ') || trimmed.starts_with('※') || trimmed.starts_with('*') || trimmed.starts_with('＊') {
        return false;
    }
    if trimmed.contains(':') || trimmed.contains('：') {
        return false;
    }
    // "UB1616" is the size code of a unit bath, written inside the 浴室
    if trimmed.starts_with("UB") && trimmed[2..].starts_with(|c: char| c.is_ascii_digit()) { return false; }
    let compact = strip_mid_dots(trimmed);
    let compact_up = compact.to_ascii_uppercase();
    let skip = [
        "台", "機", "器", "冷蔵庫", "冷凍庫", "車庫", "金庫", "ボックス", "図", "参照", "詳細",
        "ホールダウン", "パネル", "推奨", "サイズ", "ナリ", "地中梁",
        "コンクリート", "コン", "ナシ", "なし", "無し", "範囲", "下地",
        "上端", "見切", "取付", "配管", "ダクト", "ガラリ", "点検口", "人通口", "ニッチ",
        "用途", "使用しない", "対象外", "照明", "スポット", "スイッチ", "カーテン",
    ];
    let hit = trimmed.ends_with('室')
        || has_standalone_ut(trimmed)
        || ROOM_WORDS.iter().any(|w| trimmed.contains(w) || compact.contains(w) || compact_up.contains(w));
    hit && !skip.iter().any(|w| trimmed.contains(w))
}
/// "GL+545", "1FL", "設計GL", "軒高", "最高の高さ", "CH=2,430": a height reference, which only sections and elevations carry.
pub fn is_level_text(t: &str) -> bool {
    // "上端FL+2,000" on a plan is a window head height, not a level line: only GL-based heights and the named levels count
    if t.chars().count() > 24 { return false; }
    t.contains("設計GL") || t.contains("軒高") || t.contains("最高の高さ") || t.contains("最高高さ")
        || (t.contains("GL") && t.bytes().any(|c| c.is_ascii_digit()))
}

const TITLES: &[(&str, &str, f64)] = &[
    ("平面凡例", "schedule", 5.0), ("凡例", "schedule", 4.5), ("建物概要", "schedule", 4.5), ("案内図", "site", 3.5),
    ("平面詳細図", "plan", 4.0), ("平面図", "plan", 4.0), ("断面詳細図", "section", 4.0), ("断面図", "section", 4.0), ("矩計", "section", 4.0),
    ("立面図", "elevation", 4.0), ("基礎伏図", "foundation", 4.0), ("基礎図", "foundation", 3.0), ("床下区画図", "foundation", 4.0), ("床下平面図", "foundation", 4.0), ("床下区割図", "foundation", 4.0), ("配置図", "site", 4.0), ("展開図", "interior-elevation", 4.0),
    ("床伏図", "framing", 4.0), ("小屋伏図", "framing", 4.0), ("梁伏図", "framing", 4.0), ("屋根伏図", "framing", 4.0), ("天井伏図", "framing", 4.0), ("土台伏図", "framing", 4.0),
    ("建具表", "schedule", 4.0), ("仕上表", "schedule", 4.0), ("面積表", "schedule", 3.0), ("特記仕様", "schedule", 3.0), ("詳細図", "detail", 2.0), ("納まり", "detail", 2.0),
];
const FOUNDATION_WORDS: &[&str] = &["耐圧版", "立上り", "立上がり", "人通口", "アンカー", "鋼製束", "土間コン", "捨てコン", "地中梁", "ベタ基礎", "べた基礎", "布基礎", "床下点検", "給気室", "熱源室", "床下区画", "床下平面", "床下AC", "床下暖房", "放熱器"];
const SITE_WORDS: &[&str] = &["道路", "隣地", "境界", "敷地", "真北", "幅員", "駐車", "延焼"];
const ELEVATION_WORDS: &[&str] = &["東立面", "西立面", "南立面", "北立面", "東面", "西面", "南面", "北面"];

/// The drawing type of a file name (a weak hint only: one file often holds several drawings).
pub fn type_of_name(file: &str) -> Option<&'static str> {
    let f = super::prim::fold(file);
    if f.contains("凡例") || f.contains("概要") { return Some("schedule"); }
    TITLES.iter().find(|t| f.contains(t.0)).map(|t| t.1).or_else(|| if f.contains("基礎") { Some("foundation") } else if f.contains("配置") { Some("site") } else { None })
}

struct Verdict { kind: &'static str, confidence: f64, evidence: Vec<String>, title: Option<String>, scores: Vec<(&'static str, f64)> }

fn classify(flat: &Flat, prims: &[usize], scale: f64, hint: Option<&'static str>) -> Verdict {
    let mut score: HashMap<&'static str, f64> = HashMap::new();
    let mut evidence: Vec<String> = Vec::new();
    let mut add = |k: &'static str, w: f64, why: String, ev: &mut Vec<String>| { *score.entry(k).or_default() += w; ev.push(format!("{k}: {why}")); };
    let (mut rooms, mut areas, mut levels, mut sec_dim_words, mut texts, mut lines, mut axis, mut swings, mut diag, mut small_arcs, mut total) = (0, 0, 0, 0usize, 0usize, 0usize, 0usize, 0, 0usize, 0usize, 0usize);
    let (mut fw, mut sw, mut ew): (HashSet<&str>, HashSet<&str>, HashSet<&str>) = Default::default();
    let mut title: Option<(f64, String)> = None;
    let mut seen_titles: HashSet<(&str, &str)> = HashSet::new();
    for &i in prims {
        let p = &flat.prims[i];
        total += 1;
        match &p.shape {
            Shape::Text { text, h, .. } => {
                texts += 1;
                let t = text.as_str();
                let t_folded = super::prim::fold(t);
                let t_compact: String = t_folded.chars().filter(|c| !c.is_whitespace()).collect();
                let n = t_compact.chars().count();
                let is_ref_note = t_compact.contains("参照") || t_compact.starts_with('※') || t_compact.contains("による");
                if n <= 20 && !is_ref_note {
                    if let Some(hit) = TITLES.iter().find(|x| t_compact.contains(x.0)) {
                        // a drawing title is a short text; taller letters make it more surely the title
                        let paper_h = h / scale;
                        if seen_titles.insert((hit.1, hit.0)) {
                            let w = hit.2 * if paper_h >= 3.5 { 1.5 } else { 1.0 } * if n <= 12 { 1.0 } else { 0.6 };
                            add(hit.1, w, format!("title text \"{}\"", hit.0), &mut evidence);
                        }
                        // Prefer architectural drawing titles ("plan", "foundation", "section") over side-margin legend titles ("schedule")
                        let title_rank = if matches!(hit.1, "plan" | "foundation" | "section" | "elevation") { paper_h + 100.0 } else { paper_h };
                        if title.as_ref().is_none_or(|x| title_rank > x.0) { title = Some((title_rank, t_compact.clone())); }
                    }
                }
                if is_room_name(t) { rooms += 1; }
                if t.contains("m2") || t.contains('㎡') || t.ends_with('帖') || t.ends_with('畳') { areas += 1; }
                if is_level_text(t) { levels += 1; }
                if ["階高", "天井高", "床高", "軒先高さ", "建物高さ"].iter().any(|w| t.contains(w)) { sec_dim_words += 1; }
                for w in FOUNDATION_WORDS { if t.contains(w) { fw.insert(w); } }
                for w in SITE_WORDS { if t.contains(w) { sw.insert(w); } }
                for w in ELEVATION_WORDS { if t.contains(w) { ew.insert(w); } }
            }
            Shape::Line { a, b } => {
                lines += 1;
                let (dx, dy) = ((b[0] - a[0]).abs(), (b[1] - a[1]).abs());
                let n = dx.hypot(dy);
                if dx <= n * 0.02 || dy <= n * 0.02 { axis += 1; } else if n > 1.0 { diag += 1; }
            }
            Shape::Arc { r, sweep, full, .. } => {
                let deg = sweep.abs().to_degrees();
                if !*full && (500.0..=1100.0).contains(r) && (70.0..=110.0).contains(&deg) { swings += 1; }
                if *r < 60.0 { small_arcs += 1; }
            }
            _ => {}
        }
    }
    if rooms >= 3 { add("plan", 2.0, format!("{rooms} room names"), &mut evidence); }
    if rooms >= 6 { add("plan", 2.5, format!("{rooms} room names (dense plan)"), &mut evidence); }
    if rooms >= 2 && areas >= 2 { add("plan", 1.0, format!("{areas} area labels"), &mut evidence); }
    if swings >= 3 { add("plan", 2.0, format!("{swings} door swing arcs"), &mut evidence); }
    if levels >= 2 {
        add("section", 2.0, format!("{levels} level texts (GL / 軒高)"), &mut evidence);
        add("elevation", 2.0, format!("{levels} level texts (GL / 軒高)"), &mut evidence);
        // a section is cut through insulation and hatched members and names the rooms it cuts; an elevation is mostly outlines
        let pattern = (diag + small_arcs) as f64 / total.max(1) as f64;
        if pattern > 0.25 { add("section", 2.0, format!("{:.0}% hatch / insulation pattern", pattern * 100.0), &mut evidence); }
        else { add("elevation", 1.5, "few hatch patterns".into(), &mut evidence); }
        if rooms >= 1 && swings < 3 { add("section", 1.0, format!("{rooms} room names inside"), &mut evidence); }
    }
    if levels >= 2 && swings == 0 && (sec_dim_words >= 2 || rooms >= 2) {
        add("section", 3.5, format!("section levels ({levels}) + vertical dim labels ({sec_dim_words}) with 0 door swings"), &mut evidence);
    }
    if !ew.is_empty() { add("elevation", 2.0 + ew.len() as f64, format!("facade names {}", ew.len()), &mut evidence); }
    if fw.len() >= 2 { add("foundation", (fw.len() as f64).min(4.0), format!("foundation terms {}", fw.len()), &mut evidence); }
    if sw.len() >= 2 { add("site", (sw.len() as f64).min(4.0), format!("site terms {}", sw.len()), &mut evidence); }
    if total >= 40 && texts * 100 >= total * 35 && lines > 0 && axis * 100 >= lines * 90 { add("schedule", 3.0, format!("table: {texts} texts in an axis-aligned grid"), &mut evidence); }
    if let Some(h) = hint { add(h, 1.5, "file name".into(), &mut evidence); }
    drop(add);
    // Side-margin legends ("換気凡例", "火災警報器凡例") on a dense floor plan must not override it as a schedule sheet.
    if rooms >= 6 {
        if let Some(sc) = score.get_mut("schedule") { *sc *= 0.4; }
    }
    let mut scores: Vec<(&'static str, f64)> = score.into_iter().collect();
    scores.sort_by(|a, b| b.1.total_cmp(&a.1).then(a.0.cmp(b.0)));
    let (mut kind, mut confidence) = ("unknown", 0.0);
    if let Some(&(k, top)) = scores.first() {
        let second = scores.get(1).map_or(0.0, |x| x.1);
        kind = k;
        confidence = (((top - second) / (top + 1.0)).clamp(0.05, 0.99) * 100.0).round() / 100.0;
    }
    Verdict { kind, confidence, evidence, title: title.map(|x| x.1), scores }
}

/// The box that holds the middle 98% of the points on each axis, grown by `grow` of its size: stray entities far off the
/// sheet (a forgotten point at -1000 mm) must not stretch a drawing.
fn robust_box(pts: &mut [P], grow: f64) -> Option<B> {
    if pts.is_empty() { return None; }
    let n = pts.len();
    let (lo, hi) = (n / 100, n - 1 - n / 100);
    let mut xs: Vec<f64> = pts.iter().map(|p| p[0]).collect();
    let mut ys: Vec<f64> = pts.iter().map(|p| p[1]).collect();
    xs.sort_by(|a, b| a.total_cmp(b));
    ys.sort_by(|a, b| a.total_cmp(b));
    let (w, h) = ((xs[hi] - xs[lo]).max(1.0), (ys[hi] - ys[lo]).max(1.0));
    Some([xs[lo] - w * grow, ys[lo] - h * grow, xs[hi] + w * grow, ys[hi] + h * grow])
}

fn overlap_share(a: B, b: B) -> f64 {
    let w = a[2].min(b[2]) - a[0].max(b[0]);
    let h = a[3].min(b[3]) - a[1].max(b[1]);
    if w <= 0.0 || h <= 0.0 { return 0.0; }
    let small = ((a[2] - a[0]) * (a[3] - a[1])).min((b[2] - b[0]) * (b[3] - b[1])).max(1e-9);
    w * h / small
}

pub struct GroupStat { pub group: u8, pub scale: f64, pub count: usize, pub inside: usize, pub paper: B }
pub struct Views { pub views: Vec<View>, /// primitives far outside the sheet, in no view
    pub off_sheet: Vec<usize>, pub groups: Vec<GroupStat> }

/// All views of the drawing, sheet (frame and title block) first when there is one.
pub fn views(flat: &Flat, file_name: Option<&str>, group_name: &dyn Fn(u8) -> String) -> Views {
    let mut by_group: HashMap<u8, Vec<usize>> = HashMap::new();
    for (i, p) in flat.prims.iter().enumerate() { by_group.entry(p.group).or_default().push(i); }
    let mut groups: Vec<u8> = by_group.keys().copied().collect();
    groups.sort_unstable();
    let is_fnd_group = |g: u8| -> bool { group_name(g).contains("基礎") };
    let hint = file_name.and_then(type_of_name);
    let boxed = |prims: &[usize]| bbox(prims.iter().flat_map(|&i| flat.prims[i].points())).unwrap_or([0.0; 4]);
    let mut out = Vec::new();
    let mut off_sheet = Vec::new();
    // Offices lay several pages side by side in one file, so the paper frame does not bound the drawing; only strays far
    // from the bulk of their group are left out. The frame tells which views are on the page that prints (on_paper).
    let paper_mid = |i: usize| { let p = &flat.prims[i]; let (m, s) = (p.mid(), flat.scales[p.group as usize]); [m[0] / s, m[1] / s] };
    let frame = flat.paper.map(|(_, b)| { let (w, h) = (b[2] - b[0], b[3] - b[1]); [b[0] - w * 0.03, b[1] - h * 0.03, b[2] + w * 0.03, b[3] + h * 0.03] });
    let mut stats: Vec<GroupStat> = Vec::new();
    let mut kept: HashMap<u8, Vec<usize>> = HashMap::new();
    for &g in &groups {
        let scale = flat.scales[g as usize];
        let mut pts: Vec<P> = by_group[&g].iter().map(|&i| paper_mid(i)).collect();
        let limit = robust_box(&mut pts.clone(), 0.5);
        let (inside, outside): (Vec<usize>, Vec<usize>) = by_group[&g].iter().partition(|&&i| limit.is_none_or(|b| super::prim::inside(b, paper_mid(i))));
        stats.push(GroupStat { group: g, scale, count: pts.len(), inside: inside.len(), paper: robust_box(&mut pts, 0.0).unwrap_or([0.0; 4]) });
        off_sheet.extend(outside);
        if !inside.is_empty() { kept.insert(g, inside); }
    }
    // A 1/1 group beside scaled groups holds the sheet: frame, title block, notes on the paper. What it holds away from
    // the paper is looked at like any other group (a full-size drawing, the frame of a second page).
    let scaled = kept.keys().any(|g| flat.scales[*g as usize] != 1.0);
    let sheet_group = groups.iter().copied().find(|g| kept.contains_key(g) && flat.scales[*g as usize] == 1.0 && scaled);
    if let Some(g) = sheet_group {
        let all = kept.remove(&g).unwrap_or_default();
        let (prims, rest): (Vec<usize>, Vec<usize>) = match frame { Some(f) => all.into_iter().partition(|&i| super::prim::inside(f, paper_mid(i))), None => (all, Vec::new()) };
        if !rest.is_empty() { kept.insert(g, rest); }
        if !prims.is_empty() {
            out.push(View { on_paper: true, group: g, scale: 1.0, bbox: boxed(&prims), parts: vec![Part { group: g, prims: prims.clone(), kind: "sheet", confidence: 0.9 }], prims,
                kind: "sheet", confidence: 0.9, evidence: vec!["sheet: 1/1 layer group beside scaled groups".into()], title: None, scores: vec![] });
        }
    }
    // parts: the pieces of each group that sit together on the paper (paper mm boxes)
    struct Piece { group: u8, scale: f64, prims: Vec<usize>, paper: B }
    let piece_on_paper = |pb: B, fr: Option<B>| -> bool {
        fr.is_none_or(|f| super::prim::inside(f, [(pb[0] + pb[2]) * 0.5, (pb[1] + pb[3]) * 0.5]))
    };
    let mut pieces: Vec<Piece> = Vec::new();
    for g in groups {
        let Some(inside) = kept.get(&g) else { continue };
        let scale = flat.scales[g as usize];
        let mut chunks: Vec<Vec<usize>> = Vec::new();
        if scale > 1.0 {
            if let Some(f) = frame {
                let (fw, fh) = (f[2] - f[0], f[3] - f[1]);
                let f_pad = [f[0] - fw * 0.06, f[1] - fh * 0.06, f[2] + fw * 0.06, f[3] + fh * 0.06];
                let (on_p, off_p): (Vec<usize>, Vec<usize>) =
                    inside.iter().copied().partition(|&i| super::prim::inside(f_pad, paper_mid(i)));
                if on_p.len() >= 15 && off_p.len() >= 25 {
                    let mut pts_on: Vec<P> = on_p.iter().map(|&i| paper_mid(i)).collect();
                    let mut pts_off: Vec<P> = off_p.iter().map(|&i| paper_mid(i)).collect();
                    if let (Some(bon), Some(boff)) = (robust_box(&mut pts_on, 0.0), robust_box(&mut pts_off, 0.0)) {
                        let off_far = (boff[2] - f_pad[2])
                            .max(f_pad[0] - boff[0])
                            .max(boff[3] - f_pad[3])
                            .max(f_pad[1] - boff[1]);
                        if box_gap(bon, boff) >= 15.0 || overlap_share(bon, boff) < 0.15 || off_far >= 80.0 {
                            chunks.extend(split_group(flat, &on_p, scale));
                            chunks.extend(split_group(flat, &off_p, scale));
                        }
                    }
                }
            }
        }
        if chunks.is_empty() {
            chunks = split_group(flat, inside, scale);
        }
        for prims in chunks {
            let b = boxed(&prims);
            pieces.push(Piece { group: g, scale, paper: [b[0] / scale, b[1] / scale, b[2] / scale, b[3] / scale], prims });
        }
    }
    // pieces of different groups over the same paper area, at the same scale, are one view
    // Keep foundation pieces separate from floor-plan pieces even when the template group name is misleading.
    let piece_is_fnd: Vec<bool> = pieces
        .iter()
        .map(|pc| {
            is_fnd_group(pc.group)
                || (pc.prims.len() >= 150
                    && classify(flat, &pc.prims, pc.scale, None).kind == "foundation")
        })
        .collect();
    let mut parent: Vec<usize> = (0..pieces.len()).collect();
    fn root(p: &mut [usize], mut i: usize) -> usize { while p[i] != i { p[i] = p[p[i]]; i = p[i]; } i }
    for i in 0..pieces.len() { for j in i + 1..pieces.len() {
        let (a, b) = (&pieces[i], &pieces[j]);
        let same_scale_and_kind = piece_is_fnd[i] == piece_is_fnd[j]
            && (a.scale / b.scale - 1.0).abs() < 0.01
            && piece_on_paper(a.paper, frame) == piece_on_paper(b.paper, frame);
        if !same_scale_and_kind { continue; }
        let ov = overlap_share(a.paper, b.paper);
        if ov < 0.6 { continue; }
        let iw = (a.paper[2].min(b.paper[2]) - a.paper[0].max(b.paper[0])).max(0.0);
        let ih = (a.paper[3].min(b.paper[3]) - a.paper[1].max(b.paper[1])).max(0.0);
        let inter = iw * ih;
        let area_a = (a.paper[2] - a.paper[0]).max(0.0) * (a.paper[3] - a.paper[1]).max(0.0);
        let area_b = (b.paper[2] - b.paper[0]).max(0.0) * (b.paper[3] - b.paper[1]).max(0.0);
        let iou = inter / (area_a + area_b - inter).max(1e-9);
        let should_merge = if a.group != b.group {
            iou >= 0.25 || area_a.max(area_b) <= area_a.min(area_b) * 4.5
        } else {
            piece_on_paper(a.paper, frame) && ov >= 0.80 && iou >= 0.50
        };
        if should_merge {
            let (ri, rj) = (root(&mut parent, i), root(&mut parent, j));
            if ri != rj { parent[rj] = ri; }
        }
    } }
    if std::env::var_os("SEN_TRACE").is_some() { eprintln!("pieces {}", pieces.len()); }
    let mut merged: Vec<(usize, Vec<Piece>)> = Vec::new();
    for (i, piece) in pieces.into_iter().enumerate() {
        let r = root(&mut parent, i);
        match merged.iter_mut().find(|m| m.0 == r) { Some(m) => m.1.push(piece), None => merged.push((r, vec![piece])) }
    }
    for (_, mut ps) in merged {
        ps.sort_by_key(|a| std::cmp::Reverse(a.prims.len()));
        let (group, scale) = (ps[0].group, ps[0].scale);
        let mut prims: Vec<usize> = ps.iter().flat_map(|p| p.prims.iter().copied()).collect();
        prims.sort_unstable();
        let mut v = classify(flat, &prims, scale, hint);
        let non_fnd_title = v.title.as_deref().is_some_and(|t| {
            ["配置", "立面", "断面", "矩計", "変更履歴", "展開"].iter().any(|k| t.contains(k))
        });
        if is_fnd_group(group) && v.kind != "foundation" && !non_fnd_title {
            v.kind = "foundation";
            v.confidence = v.confidence.max(0.92);
            v.evidence.push(format!("foundation: layer group {:X} name \"{}\"", group, group_name(group)));
        }
        let gn = group_name(group);
        let is_elev_or_sec_grp = (gn.contains("立面") || gn.contains("断面") || gn.contains("矩計")) && !gn.contains("平面");
        if is_elev_or_sec_grp && v.kind == "plan" && !v.title.as_deref().is_some_and(|t| t.contains("平面")) {
            v.kind = if v.scores.iter().any(|(k, _)| *k == "section") { "section" } else { "elevation" };
            v.confidence = v.confidence.max(0.85);
            v.evidence.push(format!("{}: layer group {:X} name \"{}\"", v.kind, group, gn));
        }
        if Some(group) == sheet_group && v.kind == "unknown" && prims.len() < 400 { v.kind = "sheet"; v.confidence = 0.5; v.evidence.push("sheet: 1/1 group, a second page frame or notes beside the paper".into()); }
        let parts = ps.into_iter().map(|p| { let c = classify(flat, &p.prims, scale, None); Part { group: p.group, prims: p.prims, kind: c.kind, confidence: c.confidence } }).collect();
        let bb = boxed(&prims);
        let on_paper = frame.is_none_or(|f| super::prim::inside(f, [(bb[0] + bb[2]) / 2.0 / scale, (bb[1] + bb[3]) / 2.0 / scale]));
        out.push(View { on_paper, group, scale, bbox: bb, prims, parts, kind: v.kind, confidence: v.confidence, evidence: v.evidence, title: v.title, scores: v.scores });
    }
    Views { views: out, off_sheet, groups: stats }
}

pub fn paper_box(v: &View) -> B { [v.bbox[0] / v.scale, v.bbox[1] / v.scale, v.bbox[2] / v.scale, v.bbox[3] / v.scale] }
#[allow(dead_code)]
pub fn merged(a: B, b: B) -> B { union(a, b) }
