//! codecDocument -> toIR -> buildStructure -> modelGeometry. Keep the DLL view separate from recognition's raw view.
use sen_codec::{Doc};
use sen_codec::record::{Rec, Cls};
use sen_core::error::R;
use sen_core::json::{Obj, Value};
use sen_core::jsmath::{sin, cos, hypot};
use std::collections::{HashMap, HashSet};
use std::f64::consts::PI;

pub type Pt = [f64; 2];
pub type Box4 = [f64; 4];
pub fn pt(p: Pt) -> Value { Value::Arr(p.into_iter().map(Value::from).collect()) }
pub fn bbox(pts: impl IntoIterator<Item=Pt>) -> Option<Box4> {
    let mut b: Option<Box4> = None;
    for p in pts { if !p.iter().all(|x| x.is_finite()) { continue; }
        b = Some(match b { None => [p[0], p[1], p[0], p[1]], Some(b) => [b[0].min(p[0]), b[1].min(p[1]), b[2].max(p[0]), b[3].max(p[1])] });
    } b
}
pub fn boxes(bs: impl IntoIterator<Item=Box4>) -> Option<Box4> { bbox(bs.into_iter().flat_map(|b| [[b[0], b[1]], [b[2], b[3]]])) }
fn finite(v: f64) -> f64 { if v.is_finite() { if v == 0.0 { 0.0 } else { v } } else { f64::NAN } }
fn default(v: f64, d: f64) -> f64 { if v.is_finite() { finite(v) } else { d } }
pub fn signed_layer(rec: &Rec) -> String {
    let b = rec.base();
    let hex = |n: u16| { let n = n as i16; if n < 0 { format!("-{:X}", -(n as i32)) } else { format!("{:X}", n) } };
    format!("{}:{}", hex(b.glayer), hex(b.layer))
}
#[derive(Clone)]
pub struct Layer { pub id: String, pub name: String, pub group: String, pub scale: f64 }
#[derive(Clone)]
pub struct Geom {
    pub a: Pt, pub b: Pt, pub points: Vec<Pt>, pub text: String, pub h: f64, pub w: f64, pub angle: f64,
    pub radius: f64, pub ratio: f64, pub start: f64, pub sweep: f64, pub tilt: f64, pub children: usize,
}
impl Default for Geom {
    fn default() -> Self { Self { a: [f64::NAN;2], b: [f64::NAN;2], points: vec![], text: String::new(), h: f64::NAN, w: f64::NAN,
        angle: 0.0, radius: f64::NAN, ratio: 1.0, start: 0.0, sweep: 0.0, tilt: 0.0, children: 0 } }
}
pub struct Item { pub id: String, pub kind: &'static str, pub ty: &'static str, pub layer: String, pub editable: bool,
    pub geom: Geom, pub bbox: Option<Box4>, pub pen: Value, pub norm: String }
pub struct Index { pub hash: String, pub entities: Vec<Item>, pub by_id: HashMap<String,usize>, pub layers: Vec<Layer>,
    pub layer_map: HashMap<String,usize>, pub bbox: Option<Box4>, pub definitions: usize, pub instances: usize }

impl Index {
    pub fn layer(&self, id: &str) -> Option<&Layer> { self.layer_map.get(id).map(|&i| &self.layers[i]) }
    pub fn new(bytes: &[u8], doc: &Doc, hash: String) -> R<Self> {
        let layers: Vec<Layer> = (0..16).flat_map(|g| (0..16).map(move |l| Layer { id: format!("{:X}:{:X}",g,l),
            name: doc.header.layer_name(g,l).into(), group: doc.header.group_name(g).into(), scale: doc.header.scale(g) })).collect();
        let layer_map: HashMap<String,usize> = layers.iter().enumerate().map(|(i,l)| (l.id.clone(),i)).collect();
        let counts = record_counts(bytes, doc)?;
        let mut expand = Expansion::new(doc);
        let mut entities = Vec::with_capacity(doc.entities.len());
        for e in &doc.entities {
            let rec = &e.rec; let layer = signed_layer(rec);
            let scale = layer_map.get(&layer).map_or(f64::NAN, |&i| layers[i].scale);
            let mut kids = Children::default();
            if scale.is_finite() && scale > 0.0 { expand.visit(rec, [scale,0.0,0.0,scale,0.0,0.0], &mut vec![], &mut kids); }
            let (kind, geom, bbox) = model_geometry(rec, scale, kids);
            let b = rec.base();
            let editable = if let Rec::Sen(s) = rec {
                scale.is_finite() && scale > 0.0 && doc.version >= 351 && b.group == 0 && b.sflg == 0
                    && s.start.iter().chain(&s.end).all(|v| v.is_finite() && v.abs() <= 1e7)
                    && counts.get(sen_codec::encode_record(doc,rec)?.as_slice()) == Some(&1)
            } else { false };
            let norm = super::context::normalize(&geom.text);
            // convertEntity lists m_nPenWidth explicitly for dimensions, so pre-351 absence becomes 0 there only.
            let width = if matches!(rec,Rec::Sunpou(_)) { Some(b.pen_width.unwrap_or(0)) } else { b.pen_width };
            let pen = Obj::new().with("color", b.pen_color as i16 as i32).with("style", b.pen_style)
                .with("width", width.map(|v| Value::from(v as i16 as i32))).into();
            entities.push(Item { id: e.id.clone(), kind, ty: rec.cls().type_name(), layer, editable, geom, bbox, pen, norm });
        }
        let clean_bbox = boxes(
            entities
                .iter()
                .filter_map(|e| e.bbox)
                .filter(|b| b.iter().all(|v| v.is_finite() && v.abs() <= 1e7)),
        );
        let bbox = clean_bbox.or_else(|| boxes(entities.iter().filter_map(|e| e.bbox)));
        let by_id = entities.iter().enumerate().map(|(i,e)| (e.id.clone(),i)).collect();
        Ok(Self { hash, entities, by_id, layers, layer_map, bbox, definitions: doc.blocks.len(), instances: expand.instances })
    }
}

// patchLine's Buffer.indexOf checks every byte, including headers, other classes and block definitions.
fn record_counts(bytes: &[u8], doc: &Doc) -> R<HashMap<Vec<u8>,usize>> {
    let mut wanted = HashMap::new(); let mut lows = HashSet::new();
    if doc.version < 351 { return Ok(wanted); }
    for e in &doc.entities { if e.cls() == Cls::Sen {
        let n = sen_codec::encode_record(doc,&e.rec)?;
        lows.insert(u32::from_le_bytes(n[15..19].try_into().unwrap())); wanted.insert(n,0);
    } }
    if bytes.len() >= 47 { for i in 0..=bytes.len()-47 {
        if lows.contains(&u32::from_le_bytes(bytes[i+15..i+19].try_into().unwrap())) {
            if let Some(n) = wanted.get_mut(&bytes[i..i+47]) { *n += 1; }
        }
    } }
    Ok(wanted)
}
#[derive(Default)]
struct Children { count: usize, points: Vec<Pt> }
struct Expansion<'a> { defs: HashMap<i32,Option<&'a sen_codec::Entity>>, expanded: usize, instances: usize, truncated: bool }
type Matrix = [f64;6];
fn compose(a: Matrix,b: Matrix) -> Matrix { [a[0]*b[0]+a[2]*b[1],a[1]*b[0]+a[3]*b[1],a[0]*b[2]+a[2]*b[3],a[1]*b[2]+a[3]*b[3],a[0]*b[4]+a[2]*b[5]+a[4],a[1]*b[4]+a[3]*b[5]+a[5]] }
fn transform(m: Matrix,p: Pt) -> Pt { [m[0]*p[0]+m[2]*p[1]+m[4],m[1]*p[0]+m[3]*p[1]+m[5]] }
impl<'a> Expansion<'a> {
    fn new(doc: &'a Doc) -> Self { let mut defs = HashMap::new(); for b in &doc.blocks { if let Rec::List(l) = &b.rec {
        match defs.entry(l.number) {
            std::collections::hash_map::Entry::Occupied(mut e) => { e.insert(None); }
            std::collections::hash_map::Entry::Vacant(e) => { e.insert(Some(b)); }
        }
    } } Self { defs, expanded: 0, instances: 0, truncated: false } }
    fn visit(&mut self, rec: &Rec, m: Matrix, ancestors: &mut Vec<i32>, out: &mut Children) {
        if self.truncated { return; }
        if self.expanded + self.instances >= 100000 { self.truncated = true; return; }
        if !m.iter().all(|v| v.is_finite()) { return; }
        if let Rec::Block(b) = rec {
            let c=cos(finite(b.rotation)); let s=sin(finite(b.rotation));
            let bm = [c*finite(b.scale_x),s*finite(b.scale_x),-s*finite(b.scale_y),c*finite(b.scale_y),finite(b.at[0]),finite(b.at[1])];
            let next = compose(m,bm); self.instances+=1;
            let no = b.number as i32;
            if !next.iter().all(|v| v.is_finite()) || ancestors.contains(&no) || ancestors.len()>=32 { return; }
            if let Some(Some(def)) = self.defs.get(&no).copied() {
                ancestors.push(no); for ch in def.children.as_deref().unwrap_or(&[]) { self.visit(&ch.rec,next,ancestors,out); } ancestors.pop();
            } return;
        }
        out.count+=1; self.expanded+=1;
        let pts = match rec { Rec::Sen(s)=>vec![s.start,s.end], Rec::Moji(t)=>vec![t.start], Rec::Ten(t)=>vec![t.at], _=>vec![] };
        if pts.iter().flatten().all(|v| v.is_finite()) {
            let pts: Vec<Pt> = pts.into_iter().map(|p| transform(m,[finite(p[0]),finite(p[1])])).collect();
            if pts.iter().flatten().all(|v| v.is_finite()) { out.points.extend(pts); }
        }
        if let Rec::Sunpou(d) = rec { self.visit(&Rec::Sen(d.sen.clone()),m,ancestors,out); self.visit(&Rec::Moji(d.moji.clone()),m,ancestors,out); }
    }
}
fn model_geometry(rec: &Rec, scale: f64, kids: Children) -> (&'static str,Geom,Option<Box4>) {
    let sc = |v: f64| if scale.is_finite() && scale>0.0 && v.is_finite() { finite(v)*scale } else { f64::NAN };
    let p = |p: Pt| [sc(p[0]),sc(p[1])];
    let mut g = Geom::default();
    let (kind,b) = match rec {
        Rec::Sen(s) => { g.a=p(s.start); g.b=p(s.end); ("line",bbox([g.a,g.b])) },
        Rec::Moji(t) => {
            g.a=p(t.start); g.b=p(t.end); g.h=finite(t.size_y); g.w=finite(t.size_x); g.angle=default(t.degrees,0.0); g.text=t.text.text.clone();
            let h=sc(t.size_y); let b=bbox([g.a,g.b]).map(|b| if h.is_finite() { if g.angle != 0.0 { [b[0]-h,b[1]-h,b[2]+h,b[3]+h] } else { [b[0],b[1],b[2],b[3]+h] } } else {b}); ("text",b)
        },
        Rec::Enko(a) => {
            g.a=p(a.center); g.radius=sc(a.radius); g.ratio=default(a.flatness,1.0); g.tilt=default(a.tilt,0.0)*180.0/PI;
            g.start=default(a.start,0.0)*180.0/PI; g.sweep=if a.full as i32==1 {360.0} else {default(a.sweep,0.0)*180.0/PI};
            let b=if g.radius.is_finite() && g.a.iter().all(|v| v.is_finite()) { bbox(arc_points(&g,64)) } else {None}; ("arc",b)
        },
        Rec::Ten(t) => {g.a=p(t.at); ("point",bbox([g.a]))},
        Rec::Solid(s) => { g.points=s.p.iter().map(|q| p(*q)).filter(|q| q.iter().all(|v| v.is_finite())).collect(); ("solid",bbox(g.points.iter().copied())) },
        Rec::Block(b) => {g.a=p(b.at); g.children=kids.count; ("block",bbox(std::iter::once(g.a).chain(kids.points)))},
        Rec::Sunpou(_) => ("dim",None), _ => ("other",None),
    }; (kind,g,b)
}
pub fn arc_points(g: &Geom,n: usize) -> Vec<Pt> {
    let sweep=if g.sweep==0.0 {360.0} else {g.sweep}; let tilt=g.tilt*PI/180.0;
    (0..=n).map(|i| {let a=(g.start+sweep*i as f64/n as f64)*PI/180.0; let x=g.radius*cos(a); let y=g.radius*g.ratio*sin(a);
        [g.a[0]+x*cos(tilt)-y*sin(tilt),g.a[1]+x*sin(tilt)+y*cos(tilt)] }).collect()
}
fn segments(e: &Item) -> Vec<(Pt,Pt)> {
    let g=&e.geom;
    match e.kind {
        "line"=>vec![(g.a,g.b)], "point"=>vec![(g.a,g.a)],
        "arc" if e.bbox.is_some()=>arc_points(g,32).windows(2).map(|p| (p[0],p[1])).collect(),
        "solid" if !g.points.is_empty()=>g.points.iter().enumerate().map(|(i,&p)| (p,g.points[(i+1)%g.points.len()])).collect(),
        _=>match e.bbox { Some([a,b,c,d])=>vec![([a,b],[c,b]),([c,b],[c,d]),([c,d],[a,d]),([a,d],[a,b])],None=>vec![] },
    }
}
fn js_min(a:f64,b:f64)->f64 {if a.is_nan()||b.is_nan(){f64::NAN}else{a.min(b)}}
fn point_segment(p:Pt,a:Pt,b:Pt)->f64 {
    let dx=b[0]-a[0]; let dy=b[1]-a[1]; let len=dx*dx+dy*dy;
    let t=if len!=0.0 && !len.is_nan() {let t=((p[0]-a[0])*dx+(p[1]-a[1])*dy)/len; if t.is_nan(){t}else{t.clamp(0.0,1.0)}} else {0.0};
    hypot(p[0]-a[0]-t*dx,p[1]-a[1]-t*dy)
}
fn seg_seg(a:Pt,b:Pt,c:Pt,d:Pt)->f64 {
    let cross=|o:Pt,p:Pt,q:Pt| (p[0]-o[0])*(q[1]-o[1])-(p[1]-o[1])*(q[0]-o[0]);
    let (d1,d2,d3,d4)=(cross(c,d,a),cross(c,d,b),cross(a,b,c),cross(a,b,d));
    if ((d1>0.0&&d2<0.0)||(d1<0.0&&d2>0.0))&&((d3>0.0&&d4<0.0)||(d3<0.0&&d4>0.0)){return 0.0;}
    [point_segment(a,c,d),point_segment(b,c,d),point_segment(c,a,b),point_segment(d,a,b)].into_iter().fold(f64::INFINITY,js_min)
}
pub fn bbox_distance(a:Option<Box4>,b:Option<Box4>)->f64 { match (a,b) { (Some(a),Some(b))=>hypot(0.0f64.max(a[0]-b[2]).max(b[0]-a[2]),0.0f64.max(a[1]-b[3]).max(b[1]-a[3])),_=>f64::INFINITY } }
pub fn distance(a:&Item,b:&Item)->f64 {let sa=segments(a);let sb=segments(b);if sa.is_empty()||sb.is_empty(){return bbox_distance(a.bbox,b.bbox);}
    let mut best=f64::INFINITY;for &(p,q) in &sa {for &(s,t) in &sb {best=js_min(best,seg_seg(p,q,s,t));}} best }
