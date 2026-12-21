//! Drawing understanding: from lines, arcs and texts to what the drawing shows.
//!
//! Layers of the model (docs: the proposal "BAQOOL CLI 도면 이해력 강화 방안"):
//!   0 views      which drawings the sheet holds and what type each is (view.rs)
//!   1 roles      what each layer is for (layers.rs)
//!   2 elements   walls, openings, rooms, dimensions, hatch regions, section layers
//!   3 relations  which wall hosts a window, which rooms a door joins, what a dimension measures
//!   4 checks     disagreements and everything that was not understood
//! Geometry is decided here, deterministically, with the entity ids as evidence; a model reading the answer only has to
//! judge what stays ambiguous.

pub mod assembly;
pub mod foundation;
pub mod grid;
pub mod layers;
pub mod plan;
pub mod render;
pub mod section;
pub mod prim;
pub mod view;

use sen_codec::{record::Rec};
use sen_core::error::{fail_with, R};
use sen_core::json::{Obj, Value};
use std::collections::HashMap;

fn r0(v: f64) -> f64 { if v.is_finite() { v.round() } else { 0.0 } }
fn boxv(b: prim::B) -> Value { Value::Arr(b.iter().map(|v| Value::from(r0(*v))).collect()) }

pub struct Model { pub flat: prim::Flat, pub views: Vec<view::View>, pub off_sheet: Vec<usize>, pub groups: Vec<view::GroupStat>, pub roles: Vec<Vec<layers::LayerRole>> }

pub fn build(doc: &sen_codec::Doc, file_name: Option<&str>) -> Model {
    let flat = prim::flatten(doc);
    if std::env::var_os("SEN_TRACE").is_some() { eprintln!("flat {}", flat.prims.len()); }
    let gname = |g: u8| doc.header.group_name(g as usize).to_owned();
    let view::Views { views, off_sheet, groups } = view::views(&flat, file_name, &gname);
    let name = |g: u8, l: u8| doc.header.layer_name(g as usize, l as usize).to_owned();
    if std::env::var_os("SEN_TRACE").is_some() { eprintln!("views {}", views.len()); }
    let roles = views.iter().map(|v| layers::roles(&flat, v, &name)).collect();
    Model { flat, views, off_sheet, groups, roles }
}

fn pt(p: prim::P) -> Value { Value::Arr(vec![Value::from(r0(p[0])), Value::from(r0(p[1]))]) }
fn r2(v: f64) -> f64 { (v * 100.0).round() / 100.0 }
fn ids(flat: &prim::Flat, v: &[usize]) -> Value { Value::Arr(v.iter().map(|&i| Value::from(flat.prims[i].id.as_str())).collect()) }

/// The building elements of a plan view, with refs ("wall:3") that other elements point at.
fn plan_elements(flat: &prim::Flat, p: &plan::Plan) -> Value {
    let refs = |k: &str, v: &[usize]| Value::Arr(v.iter().map(|i| Value::from(format!("{}:{}", k, i + 1))).collect());
    let walls: Vec<Value> = p.walls.iter().enumerate().map(|(i, w)| Obj::new().with("ref", format!("wall:{}", i + 1)).with("a", pt(w.a)).with("b", pt(w.b))
        .with("length", r0(prim::dist(w.a, w.b))).with("thickness", r0(w.thickness)).with("exterior", w.exterior).with("confidence", w.confidence)
        .with("gridAxis", w.grid_axis.map(|c| c.to_string())).with("gridCoord", w.grid_coord).with("onModule", w.on_module)
        .with("faces", ids(flat, &w.faces)).into()).collect();
    let openings: Vec<Value> = p.openings.iter().enumerate().map(|(i, o)| Obj::new().with("ref", format!("opening:{}", i + 1)).with("kind", o.kind).with("at", pt(o.at))
        .with("width", r0(o.width)).with("exterior", o.exterior).with("walls", refs("wall", &o.walls))
        .with("rooms", refs("room", &o.sides.iter().flatten().copied().collect::<Vec<_>>())).with("confidence", o.confidence).with("evidence", ids(flat, &o.evidence)).into()).collect();
    let rooms: Vec<Value> = p.rooms.iter().enumerate().map(|(i, r)| Obj::new().with("ref", format!("room:{}", i + 1)).with("names", Value::Arr(r.names.iter().map(|n| Value::from(n.as_str())).collect()))
        .with("zoneKind", r.zone_kind)
        .with("area", r2(r.area)).with("labelArea", r.label_area.map(r2)).with("bbox", boxv(r.bbox)).with("polygon", Value::Arr(r.polygon.iter().map(|q| pt(*q)).collect()))
        .with("openings", refs("opening", &r.openings)).with("neighbours", refs("room", &r.neighbours)).with("labels", ids(flat, &r.labels)).into()).collect();
    let stairs: Vec<Value> = p.stairs.iter().enumerate().map(|(i, s)| Obj::new().with("ref", format!("stair:{}", i + 1)).with("steps", s.steps).with("pitch", r0(s.pitch))
        .with("width", r0(s.width)).with("bbox", boxv(s.bbox)).with("lines", ids(flat, &s.lines)).into()).collect();
    let columns: Vec<Value> = p.columns.iter().enumerate().map(|(i, c)| Obj::new().with("ref", format!("column:{}", i + 1)).with("at", pt(c.at))
        .with("widthMm", r0(c.width_mm)).with("depthMm", r0(c.depth_mm)).with("isThrough", c.is_through).with("evidence", ids(flat, &c.evidence)).into()).collect();
    let grid: Vec<Value> = p.grid.iter().enumerate().map(|(i, g)| Obj::new().with("ref", format!("grid:{}", i + 1)).with("axis", g.axis.to_string()).with("pos", r0(g.pos))
        .with("label", g.label.clone()).with("a", pt(g.a)).with("b", pt(g.b)).with("entity", flat.prims[g.prim].id.as_str()).into()).collect();
    let mismatch: Vec<Value> = p.dim_mismatch.iter().take(50).map(|d| Obj::new().with("entity", flat.prims[d.prim].id.as_str()).with("text", d.text.as_str()).with("measured", r0(d.measured)).into()).collect();
    // what did not add up, for a person (or the AI reading this) to look at, each with the refs to check
    let mut findings: Vec<Value> = Vec::new();
    let mut find = |kind: &str, text: String, refs: Vec<String>| findings.push(Obj::new().with("kind", kind).with("text", text).with("refs", Value::Arr(refs.into_iter().map(Value::from).collect())).into());
    for (i, r) in p.rooms.iter().enumerate() {
        if r.names.len() > 1 { find("rooms-merged", format!("{} labels in one closed region: a wall or door between them was not found", r.names.len()), vec![format!("room:{}", i + 1)]); }
        if let Some(la) = r.label_area { let q = r.area / la; if q < 0.6 || q > 1.1 { find("room-area", format!("inner area {:.2} m2 against the {:.2} m2 the label states", r.area, la), vec![format!("room:{}", i + 1)]); } }
    }
    if !p.loose_labels.is_empty() { find("room-unclosed", format!("{} room labels are in no closed room ({} open to the outside)", p.loose_labels.len(), p.labels_outside), p.loose_labels.iter().map(|&i| flat.prims[i].id.clone()).collect()); }
    for d in p.dim_mismatch.iter().take(20) { find("dimension", format!("dimension reads {} but measures {:.0}", d.text, d.measured), vec![flat.prims[d.prim].id.clone()]); }
    if p.basis != "layers" { find("basis", format!("walls read from {} (the wall layers did not hold them): check the result", p.basis), vec![]); }
    Obj::new().with("basis", p.basis).with("findings", findings).with("walls", walls).with("openings", openings).with("rooms", rooms).with("stairs", stairs).with("columns", columns).with("grid", grid)
        .with("moduleGrid", assembly::module_grid_json(&p.module_grid))
        .with("dimensions", Obj::new().with("count", p.dims).with("mismatch", p.dim_mismatch.len()).with("mismatchItems", mismatch))
        .with("unplacedRoomLabels", ids(flat, &p.loose_labels)).with("labelsOutside", p.labels_outside).into()
}

/// Levels and roof pitches of a section or elevation, the stated heights checked against the drawn lines.
fn section_elements(flat: &prim::Flat, s: &section::Section) -> Value {
    let levels: Vec<Value> = s.levels.iter().enumerate().map(|(i, l)| Obj::new().with("ref", format!("level:{}", i + 1)).with("name", l.name.as_str())
        .with("stated", l.stated.map(r0)).with("measured", l.measured.map(r0)).with("y", r0(l.y)).with("text", flat.prims[l.text].id.as_str())
        .with("line", l.line.map(|j| Value::from(flat.prims[j].id.as_str()))).into()).collect();
    let pitches: Vec<Value> = s.pitches.iter().enumerate().map(|(i, p)| Obj::new().with("ref", format!("pitch:{}", i + 1)).with("text", p.text.as_str()).with("risePer10", p.rise_per_10)
        .with("at", pt(p.at)).with("entity", flat.prims[p.prim].id.as_str()).into()).collect();
    let findings: Vec<Value> = s.mismatch.iter().map(|&k| { let l = &s.levels[k];
        Obj::new().with("kind", "level-height").with("text", format!("{} is labelled {:+.0} but drawn at {:+.0} from the design GL", l.name, l.stated.unwrap_or(0.0), l.measured.unwrap_or(0.0)))
            .with("refs", Value::Arr(vec![Value::from(format!("level:{}", k + 1))])).into() }).collect();
    let chs: Vec<Value> = s.ceiling_heights.iter().map(|c| Obj::new().with("story", c.story.as_deref()).with("chMm", c.ch_mm).with("text", c.text.as_str()).with("entity", flat.prims[c.prim].id.as_str()).into()).collect();
    Obj::new().with("kind", "heights").with("findings", findings).with("designGL", s.gl.map(r0)).with("levels", levels).with("pitches", pitches)
        .with("ceilingHeights", chs)
        .with("mismatch", refs_of("level", &s.mismatch)).into()
}
fn refs_of(k: &str, v: &[usize]) -> Value { Value::Arr(v.iter().map(|i| Value::from(format!("{}:{}", k, i + 1))).collect()) }

fn blocks(doc: &sen_codec::Doc) -> Value {
    let mut uses: HashMap<i32, usize> = HashMap::new();
    for e in &doc.entities { if let Rec::Block(b) = &e.rec { *uses.entry(b.number as i32).or_default() += 1; } }
    let mut rows: Vec<(String, usize, usize)> = doc.blocks.iter().filter_map(|b| {
        let Rec::List(l) = &b.rec else { return None };
        // Jw_cad appends "@@SfigorgFlag@@n" to block names
        let name = prim::fold(l.name.text.split("@@").next().unwrap_or(""));
        Some((name, *uses.get(&l.number).unwrap_or(&0), b.children.as_ref().map_or(0, Vec::len)))
    }).collect();
    rows.sort_by(|a, b| b.1.cmp(&a.1).then(a.0.cmp(&b.0)));
    let total = rows.len();
    Obj::new().with("definitions", total)
        .with("items", Value::Arr(rows.into_iter().take(40).map(|(name, uses, children)| Obj::new().with("name", name).with("instances", uses).with("entities", children).into()).collect())).into()
}

/// What a view holds, by its type: the building elements of a plan (a foundation plan reads the same way, its walls being
/// the footing risers), the heights of a section, elevation or detail.
fn elements(m: &Model, i: usize) -> Value {
    let v = &m.views[i];
    if v.scale <= 1.0 || v.prims.len() < 8 { return Value::Null; }
    match v.kind {
        "plan" | "foundation" => {
            let mut e = plan_elements(&m.flat, &plan::plan(&m.flat, v, &m.roles[i]));
            if let Value::Obj(o) = &mut e { o.set("kind", if v.kind == "plan" { "plan" } else { "foundation: walls are footing risers, openings are gaps in them" }); }
            e
        }
        "section" | "elevation" | "detail" | "interior-elevation" => section_elements(&m.flat, &section::section(&m.flat, v)),
        _ => Value::Null,
    }
}

fn render_view(m: &Model, i: usize, args: &Obj) -> R<(String, String)> {
    let Some(v) = m.views.get(i) else { return fail_with("E_UNDERSTAND_VIEW", "no such view; understand lists them") };
    let pl = (matches!(v.kind, "plan" | "foundation") && v.scale > 1.0).then(|| plan::plan(&m.flat, v, &m.roles[i]));
    let px = match args.get("px") { Some(Value::Num(p)) => p.clamp(200.0, 8000.0), _ => 1600.0 };
    let refs = args.get("refs") != Some(&Value::Bool(false));
    Ok((format!("view:{}", i + 1), render::svg(&m.flat, v, pl.as_ref(), refs, px)))
}

/// `understand <file> --out view.svg`: one view as an image with the recognised elements and their refs drawn over it, for a
/// person or a vision model to check the reading. --data {"view":N} picks the view (default: the largest drawing).
pub fn render_file(bytes: &[u8], file_name: Option<&str>, args: &Obj) -> R<(String, String)> {
    let norm = sen_codec::jwc::normalize_to_jww_cow(bytes)?;
    let doc = sen_codec::decode(&norm, None)?;
    if let Some(p) = &doc.partial { return fail_with("E_JWW_CODEC_PARTIAL", &p.message); }
    let m = build(&doc, file_name);
    let i = match args.get("view") {
        Some(Value::Num(n)) => (*n as usize).saturating_sub(1),
        _ => m.views.iter().enumerate().filter(|(_, v)| v.kind != "sheet").max_by_key(|(_, v)| v.prims.len()).map(|x| x.0).unwrap_or(0),
    };
    render_view(&m, i, args)
}

/// `understand <file>`: the outline of the drawing (views, types, layer roles, blocks).
pub fn outline(bytes: &[u8], file_name: Option<&str>, args: &Obj) -> R<Value> {
    let fmt = sen_codec::jwc::detect_format(bytes)?;
    let source_hash = sen_core::fsx::sha256_hex(bytes);
    let norm = sen_codec::jwc::normalize_to_jww_cow(bytes)?;
    let doc = sen_codec::decode(&norm, None)?;
    if std::env::var_os("SEN_TRACE").is_some() { eprintln!("decoded {}", doc.entities.len()); }
    if let Some(p) = &doc.partial { return fail_with("E_JWW_CODEC_PARTIAL", &p.message); }
    // {"nameHint":false}: judge the drawing by its content only (measurement)
    let m = build(&doc, if args.get("nameHint") == Some(&Value::Bool(false)) { None } else { file_name });
    // {"render": <view number>, "refs": true, "px": 1600}: that view as SVG with the elements drawn over it
    if let Some(Value::Num(n)) = args.get("render") {
        let (view, svg) = render_view(&m, (*n as usize).saturating_sub(1), args)?;
        return Ok(Obj::new().with("schema", "sen-render/1").with("view", view).with("format", "svg").with("svg", svg).into());
    }
    // block (ブロック図形) names by number: a view built from blocks says which parts it places and how often
    let block_names: HashMap<i32, String> = doc.blocks.iter().filter_map(|b| match &b.rec { Rec::List(l) => Some((l.number, prim::fold(l.name.text.split("@@").next().unwrap_or("")))), _ => None }).collect();
    let mut views = Vec::new();
    for (i, v) in m.views.iter().enumerate() {
        let mut placed: HashMap<i32, (std::collections::HashSet<usize>, usize, prim::B)> = HashMap::new();
        for &k in &v.prims { let p = &m.flat.prims[k]; if let (Some(n), Some(b)) = (p.block, p.bbox()) { let e = placed.entry(n).or_insert((Default::default(), 0, b)); e.0.insert(p.ent); e.1 += 1; e.2 = prim::union(e.2, b); } }
        let mut placed: Vec<(i32, usize, usize, prim::B)> = placed.into_iter().map(|(n, (ents, count, b))| (n, ents.len(), count, b)).collect();
        placed.sort_by(|a, b| b.2.cmp(&a.2).then(a.0.cmp(&b.0)));
        let from_blocks = placed.iter().map(|x| x.2).sum::<usize>();
        let view_blocks: Value = Obj::new().with("share", if v.prims.is_empty() { 0.0 } else { r2(from_blocks as f64 / v.prims.len() as f64) })
            .with("items", Value::Arr(placed.iter().take(30).map(|(n, inst, count, b)| Obj::new().with("name", block_names.get(n).cloned().unwrap_or_default()).with("number", *n as i64)
                .with("instances", *inst).with("entities", *count).with("bbox", boxv(*b)).into()).collect())).into();
        let layers: Vec<Value> = m.roles[i].iter().map(|l| {
            let mut kinds = Obj::new();
            for (k, n) in &l.kinds { kinds.set(*k, *n); }
            Obj::new().with("id", format!("{:X}:{:X}", l.group, l.layer)).with("name", l.name.as_str()).with("role", l.role).with("source", l.source)
                .with("convention", l.convention).with("count", l.count).with("kinds", kinds).with("pattern", l.pattern).into()
        }).collect();
        views.push(Obj::new().with("ref", format!("view:{}", i + 1)).with("type", v.kind).with("confidence", v.confidence).with("title", v.title.clone())
            .with("group", format!("{:X}", v.group)).with("scale", v.scale).with("onPaper", v.on_paper)
            .with("parts", Value::Arr(v.parts.iter().map(|p| Obj::new().with("group", format!("{:X}", p.group)).with("type", p.kind).with("entityCount", p.prims.len()).into()).collect())).with("bbox", boxv(v.bbox)).with("paperBbox", boxv(view::paper_box(v)))
            .with("entityCount", v.prims.len()).with("evidence", Value::Arr(v.evidence.iter().map(|s| Value::from(s.as_str())).collect()))
            .with("layers", layers)
            .with("blocks", view_blocks).with("elements", elements(&m, i)).into());
    }
    let asm = assembly::assemble_models(&[(file_name, &m)]).map(|a| a.to_json()).unwrap_or(Value::Null);
    Ok(Obj::new().with("schema", "sen-understand/1").with("format", fmt.as_str()).with("sourceHash", source_hash).with("units", "model-mm")
        .with("entityCount", doc.entities.len()).with("primitives", m.flat.prims.len()).with("truncated", m.flat.truncated).with("offSheet", m.off_sheet.len())
        .with("paper", m.flat.paper.map(|(name, b)| Value::from(Obj::new().with("size", name).with("box", boxv(b)))))
        .with("groups", Value::Arr(m.groups.iter().map(|g| Obj::new().with("group", format!("{:X}", g.group)).with("scale", g.scale).with("entityCount", g.count)
            .with("inSheet", g.inside).with("paperBbox", boxv(g.paper)).into()).collect()))
        .with("views", views).with("assembly", asm).with("blocks", blocks(&doc))
        .with("debug", match args.get("debugLayer") { Some(Value::Str(l)) => Value::Arr(m.flat.prims.iter().filter(|p| &p.layer_id() == l).take(400)
            .map(|p| Value::from(format!("{} {} s{} c{} {:?}", p.id, p.kind(), p.style, p.color, p.points().iter().map(|q| [q[0].round(), q[1].round()]).collect::<Vec<_>>()))).collect()), _ => Value::Null })
        .into())
}
