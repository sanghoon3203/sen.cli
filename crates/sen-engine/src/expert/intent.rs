//! Forgiving bilingual (Korean / Japanese / English) drafting intent parser & empirical
//! BAQOOL drafting grammar loader.

use sen_codec::Doc;
use sen_core::json::Value;
use sen_understand::understand::plan::Plan;
use sen_understand::understand::prim;
use std::collections::{HashMap, HashSet};

pub const EMBEDDED_GRAMMAR_JSON: &str = include_str!("../../assets/drafting-grammar.json");

#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash)]
pub enum EquipKind {
    FloorGrille,
    PipeFan,
    ExhaustGrille,
    SupplyVent,
    ReturnGrille,
    VentGrille,
    FurringWall,
    AirflowArrow,
}

impl EquipKind {
    pub fn as_str(self) -> &'static str {
        match self {
            Self::FloorGrille => "floor_grille",
            Self::PipeFan => "pipe_fan",
            Self::ExhaustGrille => "exhaust_grille",
            Self::SupplyVent => "supply_vent",
            Self::ReturnGrille => "return_grille",
            Self::VentGrille => "vent_grille",
            Self::FurringWall => "furring_wall",
            Self::AirflowArrow => "airflow_arrow",
        }
    }

    pub fn parse(s: &str) -> Option<Self> {
        let low = s.to_ascii_lowercase();
        if low.contains("floor") || low.contains("床ガラリ") || low.contains("床ｶﾞﾗﾘ") || low.contains("바닥") || low.contains("유카") {
            Some(Self::FloorGrille)
        } else if low.contains("pipe") || low.contains("パイプ") || low.contains("ﾊﾟｲﾌﾟ") || low.contains("파이프") || low.contains("배기팬") {
            Some(Self::PipeFan)
        } else if low.contains("exhaust") || low.contains("排気") || low.contains("배기") {
            Some(Self::ExhaustGrille)
        } else if low.contains("supply") || low.contains("給気") || low.contains("급기") {
            Some(Self::SupplyVent)
        } else if low.contains("return") || low.contains("リタン") || low.contains("ﾘﾀﾝ") || low.contains("리탄") || low.contains("리턴") {
            Some(Self::ReturnGrille)
        } else if low.contains("vent") || low.contains("通気") || low.contains("통기") {
            Some(Self::VentGrille)
        } else if low.contains("furring") || low.contains("ふかし") || low.contains("ﾌｶｼ") || low.contains("후카시") || low.contains("덧댐") {
            Some(Self::FurringWall)
        } else if low.contains("air") || low.contains("flow") || low.contains("気流") || low.contains("矢印") || low.contains("기류") || low.contains("화살표") {
            Some(Self::AirflowArrow)
        } else {
            None
        }
    }

    pub fn default_spec(self) -> &'static str {
        match self {
            Self::FloorGrille => "床ガラリ：W165*L807(城東テクノYV-15079)",
            Self::PipeFan => "パイプファン：FY-08PPR9D",
            Self::ExhaustGrille => "排気グリル(150φ保温t25mmダクト+フード)",
            Self::SupplyVent => "給気口(フード+VU管150φ保温巻き)",
            Self::ReturnGrille => "リタンガラリ：600×600(木製、FRR製等)",
            Self::VentGrille => "天井面 通気ガラリ：W60*L910",
            Self::FurringWall => "BAQOOL用ふかし壁(105mm+12.5mm)",
            Self::AirflowArrow => "気流経路",
        }
    }

    pub fn default_note(self) -> Option<&'static str> {
        match self {
            Self::FloorGrille => Some("※給気ダクトは床ガラリ直下の配管を避けること"),
            Self::PipeFan => Some("※AC100V電源必要・高気密電気式シャッター付"),
            Self::SupplyVent => Some("※屋外フード ナスタ KS-8680AWG"),
            _ => None,
        }
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum BuilderStyle {
    Hoei,
    Logos,
    Default,
}

impl BuilderStyle {
    pub fn as_str(self) -> &'static str {
        match self {
            Self::Hoei => "豊栄建設",
            Self::Logos => "ロゴスホーム",
            Self::Default => "GLOBAL_DEFAULT",
        }
    }

    pub fn detect(doc: &Doc, view_count: usize, explicit: Option<&str>) -> Self {
        if let Some(b) = explicit {
            let low = b.to_ascii_lowercase();
            if b.contains("豊栄") || low.contains("hoei") {
                return Self::Hoei;
            }
            if b.contains("ロゴス") || low.contains("logos") {
                return Self::Logos;
            }
            if low.contains("default") || low.contains("global") {
                return Self::Default;
            }
        }
        let has_0d_vent = doc.header.layer_name(0, 13).contains("換気")
            || doc.header.group_name(5).contains("換気")
            || doc.header.group_name(6).contains("床下");
        if has_0d_vent {
            return Self::Hoei;
        }
        let has_logos_ic = doc.header.group_name(14).contains("IC")
            || doc.header.layer_name(0, 0).contains("平面図")
            || view_count >= 5;
        if has_logos_ic {
            return Self::Logos;
        }
        Self::Default
    }
}

#[derive(Clone, Debug)]
pub struct GrammarRules {
    pub style: BuilderStyle,
    pub primary_height_mm: f64,
    pub tag_height_mm: f64,
    pub subnote_height_mm: f64,
    pub line_pitch_paper_mm: f64,
    pub subnote_indent_paper_mm: f64,
    pub text_color: i64,
    pub equip_color: i64,
    pub arrow_len_mm: f64,
    pub arrow_half_width_mm: f64,
}

impl GrammarRules {
    pub fn for_style(style: BuilderStyle) -> Self {
        let parsed = sen_core::json::parse(EMBEDDED_GRAMMAR_JSON).ok();
        let node = parsed.as_ref().and_then(|root| match style {
            BuilderStyle::Hoei => root.get("builders").and_then(|b| b.get("豊栄建設")),
            BuilderStyle::Logos => root.get("builders").and_then(|b| b.get("ロゴスホーム")),
            BuilderStyle::Default => root.get("globalDefault"),
        });

        let get_f = |path: &[&str], fallback: f64| -> f64 {
            let mut cur = node;
            for k in path {
                cur = cur.and_then(|v| v.get(k));
            }
            cur.and_then(Value::as_f64)
                .filter(|v| v.is_finite() && *v > 0.0)
                .unwrap_or(fallback)
        };

        let arrow_len = get_f(&["symbolPatterns", "solidArrowheadMedianMm", "length"], 92.4).clamp(60.0, 140.0);
        let arrow_wid = get_f(&["symbolPatterns", "solidArrowheadMedianMm", "width"], 47.2).clamp(24.0, 70.0);

        match style {
            BuilderStyle::Hoei => Self {
                style,
                primary_height_mm: get_f(&["typographyRules", "recommendedPaperHeightsMm", "primaryLegend"], 3.0),
                tag_height_mm: get_f(&["typographyRules", "recommendedPaperHeightsMm", "roomEquipmentTag"], 2.5),
                subnote_height_mm: get_f(&["typographyRules", "recommendedPaperHeightsMm", "subnote"], 2.0),
                line_pitch_paper_mm: get_f(&["spatialErgonomics", "medianLegendLinePitchPaperMm"], 7.2).max(6.5),
                subnote_indent_paper_mm: get_f(&["spatialErgonomics", "medianSubnoteIndentPaperMm"], 16.2).clamp(8.0, 20.0),
                text_color: 2,
                equip_color: 1,
                arrow_len_mm: arrow_len,
                arrow_half_width_mm: arrow_wid * 0.5,
            },
            BuilderStyle::Logos => Self {
                style,
                primary_height_mm: get_f(&["typographyRules", "recommendedPaperHeightsMm", "primaryLegend"], 2.5),
                tag_height_mm: get_f(&["typographyRules", "recommendedPaperHeightsMm", "roomEquipmentTag"], 2.5),
                subnote_height_mm: get_f(&["typographyRules", "recommendedPaperHeightsMm", "subnote"], 2.0),
                line_pitch_paper_mm: get_f(&["spatialErgonomics", "medianLegendLinePitchPaperMm"], 9.0).max(6.5),
                subnote_indent_paper_mm: get_f(&["spatialErgonomics", "medianSubnoteIndentPaperMm"], 16.1).clamp(8.0, 20.0),
                text_color: 2,
                equip_color: 1,
                arrow_len_mm: arrow_len,
                arrow_half_width_mm: arrow_wid * 0.5,
            },
            BuilderStyle::Default => Self {
                style,
                primary_height_mm: get_f(&["typographyRules", "recommendedPaperHeightsMm", "primaryLegend"], 2.8),
                tag_height_mm: get_f(&["typographyRules", "recommendedPaperHeightsMm", "roomEquipmentTag"], 2.3),
                subnote_height_mm: get_f(&["typographyRules", "recommendedPaperHeightsMm", "subnote"], 2.0),
                line_pitch_paper_mm: get_f(&["spatialErgonomics", "medianLegendLinePitchPaperMm"], 8.5).max(6.5),
                subnote_indent_paper_mm: get_f(&["spatialErgonomics", "medianSubnoteIndentPaperMm"], 16.1).clamp(8.0, 20.0),
                text_color: 2,
                equip_color: 1,
                arrow_len_mm: arrow_len,
                arrow_half_width_mm: arrow_wid * 0.5,
            },
        }
    }
}

#[derive(Clone, Copy, Debug, PartialEq)]
pub enum PlacementHint {
    Auto,
    WindowPerimeter,
    ExteriorWall,
    InteriorPartition,
    RoomCenter,
    NearCoord([f64; 2]),
}

#[derive(Clone, Debug)]
pub struct DraftIntent {
    pub kind: EquipKind,
    pub room_query: Option<String>,
    pub count: usize,
    pub spec: Option<String>,
    pub note: Option<String>,
    pub tag: Option<String>,
    pub hint: PlacementHint,
    pub preferred_xy: Option<[f64; 2]>,
    pub size_mm: Option<[f64; 2]>,
    pub from_room: Option<String>,
    pub to_room: Option<String>,
    pub flow_m3h: Option<f64>,
}

#[derive(Clone, Debug)]
pub struct LayerTargets {
    pub vent_layer: String,
    pub annotation_layer: String,
    pub heat_layer: String,
    pub strategy: &'static str,
}

pub struct ComposePlan {
    pub style: BuilderStyle,
    pub grammar: GrammarRules,
    pub intents: Vec<DraftIntent>,
    pub include_legend: bool,
    pub auto_completed: bool,
}

const CORE_ARCH_LAYERS: &[&str] = &[
    "0:0", "0:1", "0:2", "0:3", "0:4", "0:5", "0:6", "0:7", "0:8", "0:9", "0:A", "0:B", "0:C",
];

pub fn is_core_arch_layer(layer: &str) -> bool {
    CORE_ARCH_LAYERS.contains(&layer)
}

pub fn resolve_target_layers(doc: &Doc, plan_group: usize, plan_scale: f64) -> LayerTargets {
    let mut counts: HashMap<String, usize> = HashMap::new();
    for e in &doc.entities {
        *counts.entry(e.layer()).or_insert(0) += 1;
    }

    let is_vent_name = |s: &str| ["換気", "BAQOOL", "空調", "プロット"].iter().any(|k| s.contains(k));
    let is_heat_name = |s: &str| ["ＰＨ", "PH", "暖房", "床下"].iter().any(|k| s.contains(k));

    let mut vent_layer: Option<(String, &'static str)> = None;
    let mut heat_layer: Option<String> = None;

    for g in 0..16usize {
        let gscale = doc.header.scale(g);
        if !gscale.is_finite() || (gscale - plan_scale).abs() > 1e-3 {
            continue;
        }
        for l in 0..16usize {
            let lid = format!("{:X}:{:X}", g, l);
            if doc.header.layer_protect(g, l) != 0 {
                continue;
            }
            let lname = doc.header.layer_name(g, l);
            if vent_layer.is_none() && is_vent_name(lname) && !is_core_arch_layer(&lid) {
                vent_layer = Some((lid.clone(), "named-ventilation-layer"));
            }
            if heat_layer.is_none() && is_heat_name(lname) && !is_core_arch_layer(&lid) {
                heat_layer = Some(lid);
            }
        }
    }

    if vent_layer.is_none() {
        for g in [14usize, 13, 12, 11, 10] {
            let gscale = doc.header.scale(g);
            if !gscale.is_finite() || (gscale - plan_scale).abs() > 1e-3 {
                continue;
            }
            let gname = doc.header.group_name(g);
            let is_ic_g = gname.contains("IC") || gname.contains("換気");
            if is_ic_g {
                for l in [4usize, 0, 1, 2, 3, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15] {
                    if doc.header.layer_protect(g, l) == 0 {
                        vent_layer = Some((format!("{:X}:{:X}", g, l), "existing-ic-group"));
                        break;
                    }
                }
                if vent_layer.is_some() {
                    break;
                }
            }
        }
    }

    if vent_layer.is_none() {
        for g in [14usize, 13, 12, 11, 10, plan_group] {
            let gscale = doc.header.scale(g);
            if !gscale.is_finite() || (gscale - plan_scale).abs() > 1e-3 {
                continue;
            }
            let order: &[usize] = if g == plan_group {
                &[13, 14, 15]
            } else {
                &[0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15]
            };
            for &l in order {
                let lid = format!("{:X}:{:X}", g, l);
                let cnt = counts.get(&lid).copied().unwrap_or(0);
                let prot = doc.header.layer_protect(g, l);
                let lname = doc.header.layer_name(g, l);
                let safe = lname.is_empty()
                    || lname.starts_with("ﾚｲﾔ")
                    || is_vent_name(lname)
                    || ["その他", "設備", "補助"].iter().any(|k| lname.contains(k));
                if cnt == 0 && prot == 0 && safe && !is_core_arch_layer(&lid) {
                    vent_layer = Some((lid, "empty-same-scale-layer"));
                    break;
                }
            }
            if vent_layer.is_some() {
                break;
            }
        }
    }

    let (vent, strategy) = vent_layer.unwrap_or_else(|| (format!("{:X}:D", plan_group), "fallback-plan-d"));
    let heat = heat_layer.unwrap_or_else(|| vent.clone());
    LayerTargets {
        annotation_layer: vent.clone(),
        vent_layer: vent,
        heat_layer: heat,
        strategy,
    }
}

pub fn expand_room_synonyms(q: &str) -> Vec<&'static str> {
    let f = prim::fold(q).to_ascii_lowercase();
    let table: &[(&[&str], &[&str])] = &[
        (&["거실", "주방", "식당", "ldk", "living", "リビング", "居間"], &["LDK", "リビング", "居間", "DK"]),
        (&["침실", "안방", "bedroom", "寝室", "洋室"], &["主寝室", "寝室", "洋室"]),
        (&["다다미", "화실", "tatami", "和室"], &["和室", "畳"]),
        (&["화장실", "toilet", "wc", "トイレ", "便所"], &["トイレ", "WC", "便所"]),
        (&["욕실", "목욕", "bath", "浴室", "ub"], &["浴室", "UB", "バス"]),
        (&["세면", "탈의", "洗", "洗面", "脱衣", "wash"], &["洗面脱衣室", "洗面所", "洗面", "脱衣室", "脱衣"]),
        (&["현관", "entrance", "genkan", "玄関"], &["玄関"]),
        (&["복도", "홀", "corridor", "hall", "廊下", "ホール"], &["廊下", "ホール"]),
        (&["수납", "드레스", "옷장", "closet", "wic", "収納", "押入", "クローク"], &["WIC", "CL", "収納", "押入", "FCL"]),
        (&["유틸", "다용도", "家事", "ランドリー"], &["ランドリー", "家事室", "ユーティリティ"]),
    ];
    let mut out = Vec::new();
    for (keys, targets) in table {
        if keys.iter().any(|k| f.contains(k)) {
            out.extend_from_slice(targets);
        }
    }
    out
}

fn room_matches(room_names: &[String], query: &str) -> bool {
    let f_q = prim::fold(query).to_ascii_lowercase();
    let syns = expand_room_synonyms(&f_q);
    for rn in room_names {
        let f_rn = prim::fold(rn).to_ascii_lowercase();
        if f_rn.contains(&f_q) || f_q.contains(&f_rn) {
            return true;
        }
        if syns.iter().any(|s| f_rn.contains(&prim::fold(s).to_ascii_lowercase())) {
            return true;
        }
    }
    false
}

fn extract_count(clause: &str) -> usize {
    let norm = prim::fold(clause);
    let chars: Vec<char> = norm.chars().collect();
    for i in 0..chars.len() {
        if chars[i].is_ascii_digit() {
            let mut j = i;
            while j < chars.len() && chars[j].is_ascii_digit() {
                j += 1;
            }
            let num: usize = chars[i..j].iter().collect::<String>().parse().unwrap_or(1);
            let after: String = chars[j..chars.len().min(j + 3)].iter().collect();
            let before = if i > 0 { chars[i - 1] } else { ' ' };
            if before == '×'
                || before == '*'
                || before.eq_ignore_ascii_case(&'x')
                || after.starts_with('개')
                || after.starts_with('台')
                || after.starts_with('箇')
                || after.starts_with('ヶ')
            {
                return num.clamp(1, 6);
            }
        }
    }
    1
}

fn parse_hint(clause: &str) -> PlacementHint {
    let low = prim::fold(clause).to_ascii_lowercase();
    if low.contains("창") || low.contains("窓") || low.contains("window") || low.contains("페리미터") || low.contains("ペリメ") {
        PlacementHint::WindowPerimeter
    } else if low.contains("외벽") || low.contains("바깥") || low.contains("外壁") || low.contains("exterior") {
        PlacementHint::ExteriorWall
    } else if low.contains("내벽") || low.contains("문위") || low.contains("間仕切") || low.contains("partition") {
        PlacementHint::InteriorPartition
    } else if low.contains("중앙") || low.contains("가운데") || low.contains("中央") || low.contains("center") {
        PlacementHint::RoomCenter
    } else {
        PlacementHint::Auto
    }
}

fn find_room_query_in_clause(clause: &str, plan: &Plan) -> Option<String> {
    let f = prim::fold(clause).to_ascii_lowercase();
    // Direct check against plan room names first
    for r in &plan.rooms {
        for rn in &r.names {
            let frn = prim::fold(rn).to_ascii_lowercase();
            if !frn.is_empty() && f.contains(&frn) {
                return Some(rn.clone());
            }
        }
    }
    // Check bilingual room keywords
    let room_tokens = [
        "거실", "주방", "침실", "안방", "다다미", "화장실", "욕실", "세면실", "탈의실", "현관", "복도", "홀", "수납",
        "드레스룸", "ldk", "リビング", "居間", "寝室", "洋室", "和室", "トイレ", "浴室", "洗面", "脱衣", "玄関", "廊下", "ホール",
    ];
    for tok in room_tokens {
        if f.contains(tok) {
            return Some(tok.to_owned());
        }
    }
    None
}

fn generate_auto_house_plan(plan: &Plan) -> Vec<DraftIntent> {
    let mut intents = Vec::new();
    let mut wet_rooms: Vec<String> = Vec::new();
    let mut hab_rooms: Vec<String> = Vec::new();
    let mut hall_room: Option<String> = None;

    for (i, r) in plan.rooms.iter().enumerate() {
        let name = r.names.first().cloned().unwrap_or_else(|| format!("室{}", i + 1));
        if r.zone_kind == "wet" || room_matches(&r.names, "화장실") || room_matches(&r.names, "세면") || room_matches(&r.names, "욕실") {
            wet_rooms.push(name.clone());
            if room_matches(&r.names, "화장실") || room_matches(&r.names, "세면") {
                intents.push(DraftIntent {
                    kind: EquipKind::PipeFan,
                    room_query: Some(name),
                    count: 1,
                    spec: Some(EquipKind::PipeFan.default_spec().to_owned()),
                    note: EquipKind::PipeFan.default_note().map(str::to_owned),
                    tag: None,
                    hint: PlacementHint::ExteriorWall,
                    preferred_xy: None,
                    size_mm: None,
                    from_room: None,
                    to_room: None,
                    flow_m3h: None,
                });
            }
        } else if r.zone_kind == "hall" || room_matches(&r.names, "홀") || room_matches(&r.names, "복도") || room_matches(&r.names, "현관") {
            if hall_room.is_none() || room_matches(&r.names, "홀") || room_matches(&r.names, "복도") {
                hall_room = Some(name);
            }
        } else if r.zone_kind == "habitable" && r.area >= 4.0 {
            let cnt = if r.area >= 18.0 { 2 } else { 1 };
            hab_rooms.push(name.clone());
            intents.push(DraftIntent {
                kind: EquipKind::FloorGrille,
                room_query: Some(name),
                count: cnt,
                spec: Some(EquipKind::FloorGrille.default_spec().to_owned()),
                note: EquipKind::FloorGrille.default_note().map(str::to_owned),
                tag: None,
                hint: PlacementHint::WindowPerimeter,
                preferred_xy: None,
                size_mm: None,
                from_room: None,
                to_room: None,
                flow_m3h: None,
            });
        }
    }

    if intents.iter().all(|i| i.kind != EquipKind::FloorGrille) {
        intents.push(DraftIntent {
            kind: EquipKind::FloorGrille,
            room_query: hab_rooms.first().cloned(),
            count: 2,
            spec: Some(EquipKind::FloorGrille.default_spec().to_owned()),
            note: EquipKind::FloorGrille.default_note().map(str::to_owned),
            tag: None,
            hint: PlacementHint::WindowPerimeter,
            preferred_xy: None,
            size_mm: None,
            from_room: None,
            to_room: None,
            flow_m3h: None,
        });
    }

    let return_target = hall_room.clone().or_else(|| hab_rooms.first().cloned());
    intents.push(DraftIntent {
        kind: EquipKind::ReturnGrille,
        room_query: return_target,
        count: 1,
        spec: Some(EquipKind::ReturnGrille.default_spec().to_owned()),
        note: None,
        tag: None,
        hint: PlacementHint::RoomCenter,
        preferred_xy: None,
        size_mm: Some([600.0, 600.0]),
        from_room: None,
        to_room: None,
        flow_m3h: None,
    });

    intents.push(DraftIntent {
        kind: EquipKind::SupplyVent,
        room_query: hall_room.clone().or_else(|| hab_rooms.first().cloned()),
        count: 1,
        spec: Some(EquipKind::SupplyVent.default_spec().to_owned()),
        note: EquipKind::SupplyVent.default_note().map(str::to_owned),
        tag: None,
        hint: PlacementHint::ExteriorWall,
        preferred_xy: None,
        size_mm: None,
        from_room: None,
        to_room: None,
        flow_m3h: None,
    });

    if let (Some(from), Some(to)) = (hab_rooms.first(), wet_rooms.first().or(hall_room.as_ref())) {
        if from != to {
            intents.push(DraftIntent {
                kind: EquipKind::AirflowArrow,
                room_query: None,
                count: 1,
                spec: None,
                note: None,
                tag: None,
                hint: PlacementHint::Auto,
                preferred_xy: None,
                size_mm: None,
                from_room: Some(from.clone()),
                to_room: Some(to.clone()),
                flow_m3h: Some(45.0),
            });
        }
    }
    if let (Some(from), Some(to)) = (hall_room.as_ref(), wet_rooms.first()) {
        if from != to {
            intents.push(DraftIntent {
                kind: EquipKind::AirflowArrow,
                room_query: None,
                count: 1,
                spec: None,
                note: None,
                tag: None,
                hint: PlacementHint::Auto,
                preferred_xy: None,
                size_mm: None,
                from_room: Some(from.clone()),
                to_room: Some(to.clone()),
                flow_m3h: Some(30.0),
            });
        }
    }
    intents
}

pub fn parse_request(request: &Value, doc: &Doc, plan: &Plan, view_count: usize) -> ComposePlan {
    let builder_str = request.get("builder").and_then(Value::as_str);
    let style = BuilderStyle::detect(doc, view_count, builder_str);
    let grammar = GrammarRules::for_style(style);

    let include_legend = request
        .get("includeLegend")
        .and_then(|v| match v {
            Value::Bool(b) => Some(*b),
            _ => None,
        })
        .unwrap_or(style == BuilderStyle::Hoei);

    let mut intents: Vec<DraftIntent> = Vec::new();
    let mut seen_rooms_with_grille: HashSet<String> = HashSet::new();

    if let Some(arr) = request.get("items").and_then(Value::as_arr) {
        for item in arr {
            let kind_raw = item
                .get("kind")
                .or_else(|| item.get("equipment"))
                .and_then(Value::as_str)
                .unwrap_or("");
            let Some(kind) = EquipKind::parse(kind_raw) else {
                continue;
            };
            let room_q = item
                .get("room")
                .or_else(|| item.get("roomName"))
                .and_then(Value::as_str)
                .map(str::to_owned);
            if kind == EquipKind::FloorGrille {
                if let Some(rq) = &room_q {
                    seen_rooms_with_grille.insert(rq.clone());
                }
            }
            let pref = item.get("preferredXy").and_then(Value::as_arr).and_then(|a| {
                if a.len() == 2 {
                    Some([a[0].as_f64()?, a[1].as_f64()?])
                } else {
                    None
                }
            });
            let hint_str = item.get("hint").and_then(Value::as_str).unwrap_or("");
            let hint = if let Some(xy) = pref {
                PlacementHint::NearCoord(xy)
            } else {
                parse_hint(hint_str)
            };
            let count = item
                .get("count")
                .and_then(Value::as_f64)
                .map(|v| (v as usize).clamp(1, 8))
                .unwrap_or(1);
            let spec = item
                .get("spec")
                .and_then(Value::as_str)
                .map(str::to_owned)
                .or_else(|| (kind != EquipKind::AirflowArrow).then(|| kind.default_spec().to_owned()));
            let note = item
                .get("note")
                .and_then(Value::as_str)
                .map(str::to_owned)
                .or_else(|| kind.default_note().map(str::to_owned));
            let tag = item.get("tag").and_then(Value::as_str).map(str::to_owned);
            let size_mm = item.get("sizeMm").and_then(Value::as_arr).and_then(|a| {
                if a.len() == 2 {
                    Some([a[0].as_f64()?, a[1].as_f64()?])
                } else {
                    None
                }
            });
            intents.push(DraftIntent {
                kind,
                room_query: room_q,
                count,
                spec,
                note,
                tag,
                hint,
                preferred_xy: pref,
                size_mm,
                from_room: item.get("from").and_then(Value::as_str).map(str::to_owned),
                to_room: item.get("to").and_then(Value::as_str).map(str::to_owned),
                flow_m3h: item.get("flowM3h").and_then(Value::as_f64),
            });
        }
    }

    if let Some(arr) = request.get("flows").and_then(Value::as_arr) {
        for fl in arr {
            let from = fl.get("from").and_then(Value::as_str).map(str::to_owned);
            let to = fl.get("to").and_then(Value::as_str).map(str::to_owned);
            let m3h = fl.get("m3h").and_then(Value::as_f64);
            if from.is_some() && to.is_some() {
                intents.push(DraftIntent {
                    kind: EquipKind::AirflowArrow,
                    room_query: None,
                    count: 1,
                    spec: None,
                    note: None,
                    tag: None,
                    hint: PlacementHint::Auto,
                    preferred_xy: None,
                    size_mm: None,
                    from_room: from,
                    to_room: to,
                    flow_m3h: m3h,
                });
            }
        }
    }

    let prompt = request.get("prompt").and_then(Value::as_str).unwrap_or("").trim();
    let mut wants_auto = matches!(request.get("auto"), Some(Value::Bool(true)));

    if !prompt.is_empty() {
        let low = prim::fold(prompt).to_ascii_lowercase();
        if low.contains("전체") || low.contains("환기계획") || low.contains("환기 계획") || low.contains("프로ット") || low.contains("プロット") || low.contains("auto") || low.contains("풀") {
            wants_auto = true;
        }
        // Split rough prompt into clauses by comma/newline/and/랑/하고/및
        let norm_sep = prompt
            .replace(['\n', ',', '、', '。', '/', '+'], "|")
            .replace("하고", "|")
            .replace("이랑", "|")
            .replace(" and ", "|");
        let clauses: Vec<&str> = norm_sep.split('|').map(str::trim).filter(|s| !s.is_empty()).collect();
        let mut last_room: Option<String> = None;
        for cl in clauses {
            let room_q = find_room_query_in_clause(cl, plan).or_else(|| last_room.clone());
            if let Some(rq) = find_room_query_in_clause(cl, plan) {
                last_room = Some(rq);
            }
            let cnt = extract_count(cl);
            let hint = parse_hint(cl);
            // A clause may name multiple equipment tokens
            let checks = [
                (EquipKind::FloorGrille, &["바닥가라리", "바닥 그릴", "유카가라리", "床ガラリ", "ｶﾞﾗﾘ", "floor_grille"][..]),
                (EquipKind::PipeFan, &["파이프팬", "배기팬", "パイプファン", "ﾊﾟｲﾌﾟﾌｧﾝ", "pipe_fan"][..]),
                (EquipKind::ExhaustGrille, &["배기그릴", "배기구", "排気グリル", "排気", "exhaust"][..]),
                (EquipKind::SupplyVent, &["급기구", "급기", "給気口", "給気", "supply"][..]),
                (EquipKind::ReturnGrille, &["리탄", "리턴", "リタン", "ﾘﾀﾝ", "return"][..]),
                (EquipKind::VentGrille, &["통기가라리", "通気ガラリ", "vent_grille"][..]),
                (EquipKind::FurringWall, &["후카시", "덧댐벽", "ふかし壁", "ふかし", "furring"][..]),
                (EquipKind::AirflowArrow, &["기류", "화살표", "気流", "airflow"][..]),
            ];
            for (kind, kws) in checks {
                let lf = prim::fold(cl).to_ascii_lowercase();
                if kws.iter().any(|k| lf.contains(k)) {
                    let already = intents.iter().any(|existing| {
                        existing.kind == kind && existing.room_query == room_q
                    });
                    if !already {
                        intents.push(DraftIntent {
                            kind,
                            room_query: room_q.clone(),
                            count: cnt,
                            spec: (kind != EquipKind::AirflowArrow).then(|| kind.default_spec().to_owned()),
                            note: kind.default_note().map(str::to_owned),
                            tag: None,
                            hint: if hint == PlacementHint::Auto && kind == EquipKind::FloorGrille {
                                PlacementHint::WindowPerimeter
                            } else {
                                hint
                            },
                            preferred_xy: None,
                            size_mm: (kind == EquipKind::ReturnGrille).then_some([600.0, 600.0]),
                            from_room: None,
                            to_room: None,
                            flow_m3h: None,
                        });
                    }
                }
            }
        }
    }

    let mut auto_completed = false;
    if intents.is_empty() || wants_auto {
        auto_completed = true;
        let auto_items = generate_auto_house_plan(plan);
        for ai in auto_items {
            let dup = intents.iter().any(|ex| {
                ex.kind == ai.kind
                    && match (&ex.room_query, &ai.room_query) {
                        (Some(a), Some(b)) => {
                            let fa = prim::fold(a).to_ascii_lowercase();
                            let fb = prim::fold(b).to_ascii_lowercase();
                            fa == fb || fa.contains(&fb) || fb.contains(&fa) || room_matches(std::slice::from_ref(b), a)
                        }
                        (None, None) => ex.from_room == ai.from_room && ex.to_room == ai.to_room,
                        _ => false,
                    }
            });
            if !dup {
                intents.push(ai);
            }
        }
    }

    ComposePlan {
        style,
        grammar,
        intents,
        include_legend,
        auto_completed,
    }
}
