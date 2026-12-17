//! Layer roles from layer and group names (core/layer-profile.mjs roleFromName): first keyword hit in ROLE_ORDER wins.

use unicode_normalization::UnicodeNormalization;

pub const ROLES: &[(&str, &[&str])] = &[
    ("frame", &["図枠", "表題", "タイトル", "図名", "title", "frame", "凡例", "方位"]),
    ("grid", &["通り芯", "通芯", "通心", "通り心", "芯", "グリッド", "grid", "基準線"]),
    ("dimension", &["寸法", "dim", "サンポウ"]),
    ("text", &["室名", "文字", "注記", "テキスト", "text", "コメント", "部屋名"]),
    ("opening", &["建具", "窓", "サッシ", "ドア", "扉", "開口", "door", "window", "sash"]),
    ("finish", &["仕上", "天井", "床材", "巾木", "タイル", "ボード", "finish"]),
    ("stair", &["階段", "stair"]),
    ("site", &["敷地", "外構", "擁壁", "道路", "隣地", "境界", "植栽", "芝", "駐車", "造成", "等高線", "塀", "site"]),
    ("roof", &["屋根", "庇", "軒", "roof"]),
    ("equipment", &["設備", "機器", "衛生", "器具", "電気", "照明", "給排水", "空調", "換気", "ダクト", "配管", "エレベ", "elevator", "キッチン", "ユニットバス", "便器"]),
    ("furniture", &["家具", "ファニチャ", "furniture", "什器"]),
    ("hatch", &["ハッチ", "色塗", "塗潰", "塗り潰", "hatch", "ベタ"]),
    ("auxiliary", &["補助", "下書", "ガイド", "guide", "aux", "作図"]),
    ("structure", &["柱", "梁", "基礎", "スラブ", "床組", "桁", "土台", "構造", "胴差", "筋かい", "筋違"]),
    ("wall", &["壁", "躯体", "間仕切", "ブロック", "wall"]),
    ("elevation", &["立面", "見付", "展開", "透視", "鳥瞰", "アイソメ", "東面", "西面", "南面", "北面"]),
];

/// String(s).normalize('NFKC').replace(/[\s　]+/gu, '').toLowerCase()
pub fn norm(s: &str) -> String {
    let n: String = s.nfkc().filter(|c| !c.is_whitespace() && *c != '\u{3000}').collect();
    n.to_lowercase()
}

fn default_layer(n: &str) -> bool {
    // ^\d+-\d+レイヤ$
    let Some(rest) = n.strip_suffix("レイヤ") else { return false };
    let Some((a, b)) = rest.split_once('-') else { return false };
    !a.is_empty() && !b.is_empty() && a.bytes().all(|c| c.is_ascii_digit()) && b.bytes().all(|c| c.is_ascii_digit())
}
fn default_group(g: &str) -> bool {
    let Some(rest) = g.strip_suffix("グループ") else { return false };
    !rest.is_empty() && rest.bytes().all(|c| c.is_ascii_digit())
}

pub fn role_from_name(name: &str, group_name: &str) -> Option<&'static str> {
    let n = norm(name).replace("インドア", "").replace("アウトドア", "");
    let g = norm(group_name);
    let named = !n.is_empty() && !default_layer(&n);
    if named {
        for (role, names) in ROLES { if names.iter().any(|k| n.contains(k)) { return Some(role); } }
    }
    if !named && !g.is_empty() && !default_group(&g) {
        for (role, names) in ROLES {
            if matches!(*role, "site" | "wall" | "elevation") { continue; }
            if names.iter().any(|k| g.contains(k)) { return Some(role); }
        }
    }
    None
}
