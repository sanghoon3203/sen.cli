//! semanticJwwDTO / restoreRecognizedModel: only fields exposed by drawing-read's objects projection.
use super::geometry::{Pt,Box4,pt};
use super::context::{trim,len,ws};
use sen_codec::{Doc,Entity};
use sen_codec::record::Rec;
use sen_core::json::{Obj,Value,js_number};
use sen_core::jsmath::{hypot,round,sin,cos};
use std::collections::{HashMap,HashSet};
use std::f64::consts::PI;
use unicode_normalization::UnicodeNormalization;

#[derive(Clone)] struct Text {id:String,layer:String,text:String,at:Pt,h:f64}
#[derive(Clone)] struct Line {id:String,layer:String,a:Pt,b:Pt}
#[derive(Clone)] struct Arc {id:String,layer:String,c:Pt,r:f64,sweep:f64,sw:f64,start:f64}
#[derive(Clone)] struct Geo {ax:usize,u0:f64,u1:f64,v0:f64,v1:f64,outward:i32}
struct Found {kind:&'static str,ty:&'static str,b:Box4,ids:Vec<String>,arc:Option<usize>,conf:f64,evidence:Vec<Value>,geo:Option<Geo>,tag:Option<usize>}
struct Tag {t:usize,code:Option<usize>,size:Option<usize>,kind:&'static str,why:Value,found:bool}
struct Col {c:Pt,size:f64,ids:Vec<String>,hatched:bool,how:&'static str,block_id:Value,block_layer:Value,block_pen:Value}
fn bv(b:Box4)->Value {Obj::new().with("x1",b[0]).with("y1",b[1]).with("x2",b[2]).with("y2",b[3]).into()}
fn min(a:f64,b:f64)->f64 {if a.is_nan()||b.is_nan(){f64::NAN}else if a==0.0&&b==0.0{if a.is_sign_negative()||b.is_sign_negative(){-0.0}else{0.0}}else{a.min(b)}}
fn max(a:f64,b:f64)->f64 {-min(-a,-b)}
// recognize.bboxOf does not discard nonfinite points (unlike context.bboxOf).
fn bbox(pts:impl IntoIterator<Item=Pt>)->Option<Box4> {let mut b:Option<Box4>=None;for p in pts{b=Some(match b{None=>[p[0],p[1],p[0],p[1]],Some(b)=>[min(b[0],p[0]),min(b[1],p[1]),max(b[2],p[0]),max(b[3],p[1])]});}b}
fn union(a:Box4,b:Box4)->Box4 {[min(a[0],b[0]),min(a[1],b[1]),max(a[2],b[2]),max(a[3],b[3])]}
fn grow(b:Box4,d:f64)->Box4 {[b[0]-d,b[1]-d,b[2]+d,b[3]+d]}
fn overlaps(a:Box4,b:Box4,t:f64)->bool {a[0]<=b[2]+t&&b[0]<=a[2]+t&&a[1]<=b[3]+t&&b[1]<=a[3]+t}
fn inside(b:Box4,p:Pt)->bool {p[0]>=b[0]&&p[0]<=b[2]&&p[1]>=b[1]&&p[1]<=b[3]}
fn rect_dist(b:Box4,p:Pt)->f64 {hypot(max(max(b[0]-p[0],0.0),p[0]-b[2]),max(max(b[1]-p[1],0.0),p[1]-b[3]))}
fn ev(ja:impl Into<String>,ko:impl Into<String>)->Value {Obj::new().with("ja",ja.into()).with("ko",ko.into()).into()}
fn cmp(a:f64,b:f64)->std::cmp::Ordering {a.partial_cmp(&b).unwrap_or(std::cmp::Ordering::Equal)}
fn object(id:String,kind:&str,label:String,b:Value,conf:f64,props:Obj)->Value {Obj::new().with("ref",id).with("kind",kind).with("label",label).with("bbox",b).with("confidence",conf).with("props",props).into()}
fn strs(v:impl IntoIterator<Item=String>)->Value {Value::Arr(v.into_iter().map(Value::from).collect())}
fn axis(l:&Line)->Option<usize> {let dx=l.b[0]-l.a[0];let dy=l.b[1]-l.a[1];let n=hypot(dx,dy);if n<1.0{None}else if dy.abs()<=n*0.035{Some(0)}else if dx.abs()<=n*0.035{Some(1)}else{None}}
fn rect(ax:usize,u0:f64,u1:f64,v0:f64,v1:f64)->Box4 {if ax==0{[u0,v0,u1,v1]}else{[v0,u0,v1,u1]}}
fn ray(lines:&[&Line],p:Pt,d:Pt)->f64 {
    let mut best=f64::INFINITY;for l in lines{let e=[l.b[0]-l.a[0],l.b[1]-l.a[1]];let den=d[0]*e[1]-d[1]*e[0];if den.abs()<1e-9{continue;}
        let t=((l.a[0]-p[0])*e[1]-(l.a[1]-p[1])*e[0])/den;let s=((l.a[0]-p[0])*d[1]-(l.a[1]-p[1])*d[0])/den;
        if t>1.0&&(0.0..=1.0).contains(&s){best=best.min(t);}
    }best
}
// The recognizer's anchored ASCII patterns, without adding a regex dependency to Cargo.toml.
fn letters_digits(s:&str,lo:usize,hi:usize,dlo:usize,dhi:usize)->bool {
    let n=s.bytes().take_while(|c|c.is_ascii_uppercase()).count();let ds=&s[n..];n>=lo&&n<=hi&&ds.len()>=dlo&&ds.len()<=dhi&&ds.bytes().all(|c|c.is_ascii_digit())
}
fn code_parts(s:&str)->Option<(&str,&str)> {
    fn suffix(s:&str)->Option<(&str,&str)>{let n=s.bytes().take_while(|c|c.is_ascii_uppercase()).count();if !(1..=5).contains(&n){return None;}
        let d=s[n..].strip_prefix([' ','-']).unwrap_or(&s[n..]);if (4..=6).contains(&d.len())&&d.bytes().all(|c|c.is_ascii_digit()){Some((&s[..n],d))}else{None}}
    if let Some(p)=suffix(s){return Some(p);}let (a,b)=s.split_once(' ')?;if letters_digits(a,2,5,0,3){suffix(b)}else{None}
}
fn window_code(s:&str)->bool {code_parts(s).is_some_and(|(a,b)|a.starts_with('Q')&&(2..=4).contains(&a.len())&&(5..=6).contains(&b.len()))}
fn code_of(s:Option<&str>)->Value {s.and_then(code_parts).map(|(a,b)|Value::from(format!("{}-{}",a,b))).unwrap_or(Value::Null)}
fn tag_kind(s:&str)->Option<&'static str> {
    for pre in ["AW","SW","FIX","W","P","窓","SD","AD","WD","D","扉","戸"] {if let Some(t)=s.strip_prefix(pre){let t=t.strip_prefix('-').unwrap_or(t);
        if t.len()<=3&&t.bytes().all(|c|c.is_ascii_digit())&&(!t.is_empty()||["FIX","窓","扉","戸"].contains(&pre)){return Some(if ["AW","SW","FIX","W","P","窓"].contains(&pre){"window"}else{"door"});}
    }}None
}
fn size_text(s:&str)->bool {
    let s=s.strip_prefix('W').unwrap_or(s);let n=s.bytes().take_while(|c|c.is_ascii_digit()||*c==b',').count();if !(3..=6).contains(&n){return false;}
    let s=s[n..].trim_start_matches(ws);let Some(c)=s.chars().next()else{return false;};if !['×','x','X','*'].contains(&c){return false;}
    let s=s[c.len_utf8()..].trim_start_matches(ws);let s=s.strip_prefix('H').unwrap_or(s);let n=s.bytes().take_while(|c|c.is_ascii_digit()||*c==b',').count();
    (3..=6).contains(&n)&&(s[n..].is_empty()||s[n..].trim_start_matches(ws)=="要確認")
}
fn mark(s:&str)->bool {s.split_once('-').is_some_and(|(a,b)|(1..=3).contains(&a.len())&&a.bytes().all(|c|c.is_ascii_uppercase())&&(1..=3).contains(&b.len())&&b.bytes().all(|c|c.is_ascii_digit()))}
fn room(s:&str)->bool {s.ends_with('室')||["LDK","DK","ＤＫ","ＬＤＫ","リビング","ダイニング","キッチン","洋室","和室","寝室","子供室","書斎","玄関","ホール","廊下","洗面","脱衣","浴室","トイレ","便所","収納","押入","物入","納戸","SIC","WIC","ＷＩＣ","クローゼット","ポーチ"].iter().any(|x|s.contains(x))}
fn unique(base:String,used:&mut HashSet<String>)->String {let mut id=base.clone();let mut k=2;while used.contains(&id){id=format!("{}-{}",base,k);k+=1;}used.insert(id.clone());id}
fn text_value(texts:&[Text],ix:Option<usize>,field:&str)->Value {ix.map_or(Value::Null,|i|match field{"text"=>texts[i].text.clone().into(),"id"=>texts[i].id.clone().into(),"at"=>pt(texts[i].at),_=>Value::Null})}
fn add_col(cols:&mut Vec<Col>,c:Pt,size:f64,ids:Vec<String>,hatched:bool,how:&'static str,block:Option<&Entity>) {
    if let Some(hit)=cols.iter_mut().find(|x|hypot(x.c[0]-c[0],x.c[1]-c[1])<20.0){hit.ids.extend(ids);hit.hatched|=hatched;return;}
    cols.push(Col{c,size,ids,hatched,how,block_id:block.map(|e|Value::from(e.id.clone())).unwrap_or(Value::Null),block_layer:block.map(|e|Value::from(e.layer())).unwrap_or(Value::Null),block_pen:block.map(|e|sen_codec::view::pen(&e.rec)).unwrap_or(Value::Null)});
}

pub fn objects(doc:&Doc)->Vec<Value> {
    let mut counts:Vec<(String,usize)>=vec![];
    for e in &doc.entities{let g=format!("{:X}",e.rec.base().glayer);if let Some(x)=counts.iter_mut().find(|x|x.0==g){x.1+=1;}else{counts.push((g,1));}}
    let count_len=counts.len();counts.retain(|x|x.0!="0"||count_len==1);counts.sort_by_key(|a|std::cmp::Reverse(a.1));let main=counts.first().map_or("0",|x|&x.0);
    let layer=|s:&str|format!("{}:{}",main,s);let in_group=|e:&Entity|e.layer().starts_with(&format!("{}:",main));
    let standards=(0..16).any(|g|format!("{:X}",g)==main&&doc.header.layer_name(g,6)=="窓");
    let office=(standards||doc.entities.iter().any(|e|e.layer()==layer("5")))&&doc.entities.iter().any(|e|e.layer()==layer("D"));
    let scale=|e:&Entity|{let b=e.rec.base();if b.glayer>=16||b.layer>=16{return f64::NAN;}let s=doc.header.scale(b.glayer as usize);if s==0.0||s.is_nan(){1.0}else{s}};
    let m=|e:&Entity,p:Pt|{let s=scale(e);[p[0]*s,p[1]*s]};
    let mut texts=vec![];let mut lines=vec![];let mut arcs=vec![];
    for e in doc.entities.iter().filter(|e|in_group(e)){match &e.rec{
        Rec::Moji(t)=>texts.push(Text{id:e.id.clone(),layer:e.layer(),text:trim(&t.text.text.nfkc().collect::<String>()).into(),at:m(e,t.start),h:t.size_y*scale(e)}),
        Rec::Sen(s)=>lines.push(Line{id:e.id.clone(),layer:e.layer(),a:m(e,s.start),b:m(e,s.end)}),
        Rec::Enko(a)=>arcs.push(Arc{id:e.id.clone(),layer:e.layer(),c:m(e,a.center),r:a.radius*scale(e),sweep:if a.full!=0{360.0}else{(a.sweep*180.0/PI).abs()},sw:if a.full!=0{360.0}else{a.sweep*180.0/PI},start:a.start*180.0/PI}),_=>{}
    }}
    let wall:Vec<_>=lines.iter().filter(|l|!office||(if standards{&["1","3","6","7"][..]}else{&["1","3","5"][..]}).iter().any(|s|l.layer==layer(s))).collect();
    let mut out=vec![];let mut seen=HashMap::new();
    for t in &texts{
        if !room(&t.text)||["台","機","器","庫","ボックス"].iter().any(|x|t.text.contains(x))||len(&t.text)>12||code_parts(&t.text).is_some(){continue;}
        let c=[t.at[0]+len(&t.text) as f64*t.h*0.45,t.at[1]+t.h/2.0];
        let b=[c[0]-ray(&wall,c,[-1.0,0.0]).min(8000.0),c[1]-ray(&wall,c,[0.0,-1.0]).min(8000.0),c[0]+ray(&wall,c,[1.0,0.0]).min(8000.0),c[1]+ray(&wall,c,[0.0,1.0]).min(8000.0)];
        let bounded=b[2]-b[0]<15000.0&&b[3]-b[1]<15000.0;let n=seen.entry(t.text.clone()).or_insert(0);*n+=1;let name=if *n>1{format!("{}{}",t.text,n)}else{t.text.clone()};
        // Room ray boxes have x1,x2,y1,y2 insertion order in JS; fallback boxes have x1,y1,x2,y2.
        let boxv=if bounded{Obj::new().with("x1",b[0]).with("x2",b[2]).with("y1",b[1]).with("y2",b[3]).into()}else{bv(grow([c[0],c[1],c[0],c[1]],900.0))};
        out.push(object(format!("room:{}",name),"room",name.clone(),boxv,if office{if bounded{0.75}else{0.4}}else if bounded{0.55}else{0.3},
            Obj::new().with("name",name).with("at",pt(c)).with("textId",t.id.as_str()).with("areaM2",if bounded{Value::from(round((b[2]-b[0])*(b[3]-b[1])/1e4)/100.0)}else{Value::Null})));
    }
    let open=if standards{vec![layer("6"),layer("7")]}else{vec![layer("5")]};let col_layer=layer("2");
    let face:Vec<_>=lines.iter().filter(|l|office&&(if standards{&["1","3"][..]}else{&["1","3","4"][..]}).iter().any(|s|l.layer==layer(s))).collect();
    let outline=bbox(if face.is_empty(){lines.iter().collect::<Vec<_>>()}else{face.clone()}.into_iter().flat_map(|l|[l.a,l.b])).unwrap_or([0.0;4]);
    let mut found=vec![];
    for (i,a) in arcs.iter().enumerate(){if (office&&!open.contains(&a.layer))||a.r<500.0||a.r>1100.0||a.sweep<70.0||a.sweep>110.0{continue;}
        let mut pts=vec![a.c];for k in 0..=8{let t=(a.start+a.sw*k as f64/8.0)*PI/180.0;pts.push([a.c[0]+a.r*cos(t),a.c[1]+a.r*sin(t)]);}
        let mut evidence=vec![ev(format!("開き円弧 r{}",js_number(round(a.r))),format!("여닫이 원호 r{}",js_number(round(a.r))))];if office{evidence.push(ev("建具レイヤ 1:5","창호 레이어 1:5"));}
        found.push(Found{kind:"door",ty:"door-swing",b:bbox(pts).unwrap_or([f64::NAN;4]),ids:vec![],arc:Some(i),conf:if office{0.8}else{0.5},evidence,geo:None,tag:None});
    }
    if office{
        struct Seg {ax:usize,u0:f64,u1:f64,v:f64}
        let segs:Vec<_>=lines.iter().filter(|l|open.contains(&l.layer)).filter_map(|l|axis(l).map(|ax|Seg{ax,u0:l.a[ax].min(l.b[ax]),u1:l.a[ax].max(l.b[ax]),v:l.a[1-ax]})).filter(|s|s.u1-s.u0>=300.0&&s.u1-s.u0<=3700.0).collect();
        let mut par:Vec<_>=(0..segs.len()).collect();fn root(p:&mut [usize],i:usize)->usize{if p[i]!=i{p[i]=root(p,p[i]);}p[i]}
        for i in 0..segs.len(){for j in i+1..segs.len(){let p=&segs[i];let q=&segs[j];if p.ax!=q.ax||(p.v-q.v).abs()>350.0{continue;}
            let ov=p.u1.min(q.u1)-p.u0.max(q.u0);if ov>=0.5*(p.u1-p.u0).min(q.u1-q.u0)||((p.v-q.v).abs()<=40.0&&ov>=-30.0){let ri=root(&mut par,i);let rj=root(&mut par,j);par[ri]=rj;}
        }}
        let mut groups:Vec<(usize,Vec<usize>)>=vec![];for i in 0..segs.len(){let r=root(&mut par,i);if let Some(g)=groups.iter_mut().find(|g|g.0==r){g.1.push(i);}else{groups.push((r,vec![i]));}}
        for (_,ixs) in groups{if ixs.len()<2{continue;}let g:Vec<_>=ixs.iter().map(|&i|&segs[i]).collect();let ax=g[0].ax;
            let u0=g.iter().map(|s|s.u0).fold(f64::INFINITY,f64::min);let u1=g.iter().map(|s|s.u1).fold(f64::NEG_INFINITY,f64::max);let v0=g.iter().map(|s|s.v).fold(f64::INFINITY,f64::min);let v1=g.iter().map(|s|s.v).fold(f64::NEG_INFINITY,f64::max);
            let b=rect(ax,u0,u1,v0,v1);if let Some(door)=found.iter_mut().find(|f|f.ty=="door-swing"&&overlaps(f.b,b,60.0)){door.b=union(door.b,b);continue;}
            let c=[(b[0]+b[2])/2.0,(b[1]+b[3])/2.0];let vm=(v0+v1)/2.0;let perp=if ax==0{[0.0,1.0]}else{[1.0,0.0]};let from=|v|if ax==0{[c[0],v]}else{[v,c[1]]};
            let out_lo=ray(&face,from(v0-1.0),[-perp[0],-perp[1]])==f64::INFINITY;let out_hi=ray(&face,from(v1+1.0),perp)==f64::INFINITY;
            let outward=if vm-outline[1-ax]<=450.0||(out_lo&&!out_hi){-1}else if outline[3-ax]-vm<=450.0||(out_hi&&!out_lo){1}else{0};
            let gap=[u0,u1].iter().all(|u|face.iter().any(|l|axis(l)==Some(ax)&&[l.a,l.b].iter().any(|p|(p[ax]-u).abs()<150.0&&p[1-ax]>v0-150.0&&p[1-ax]<v1+150.0)));
            let exterior=outward!=0;let mut evidence=vec![ev("建具レイヤ 1:5","창호 레이어 1:5"),ev(format!("平行線{}本",g.len()),format!("평행선 {}개",g.len()))];if gap{evidence.push(ev("壁線が開口端で切れる","벽선이 개구 끝에서 끊김"));}
            evidence.push(if exterior{ev("外壁上（サッシ）","외벽 위(새시)")}else{ev("内壁の二重線（引戸）","내벽의 이중선(미닫이)")});
            found.push(Found{kind:if exterior{"window"}else{"door"},ty:if exterior{"window"}else{"door-sliding"},b,ids:vec![],arc:None,conf:0.9f64.min(0.6+if gap{0.1}else{0.0}+if g.len()>=3{0.05}else{0.0}),evidence,geo:Some(Geo{ax,u0,u1,v0,v1,outward}),tag:None});
        }
        for f in &mut found{let r=if let Some(g)=&f.geo{rect(g.ax,g.u0-80.0,g.u1+80.0,g.v0-60.0-if g.outward<0{450.0}else{0.0},g.v1+60.0+if g.outward>0{450.0}else{0.0})}else{grow(f.b,60.0)};
            let mem:Vec<_>=lines.iter().filter(|l|open.contains(&l.layer)&&inside(r,l.a)&&inside(r,l.b)).collect();f.ids=mem.iter().map(|l|l.id.clone()).collect();if let Some(b)=bbox(mem.iter().flat_map(|l|[l.a,l.b])){f.b=union(f.b,b);}
        }
    }
    let mut tags:Vec<Tag>=texts.iter().enumerate().filter_map(|(i,t)|tag_kind(&t.text).map(|tk|{
        let mut near:Vec<_>=texts.iter().enumerate().filter(|(j,x)|*j!=i&&hypot(x.at[0]-t.at[0],x.at[1]-t.at[1])<t.h*4.0).collect();
        near.sort_by(|(_,p),(_,q)|cmp(hypot(p.at[0]-t.at[0],p.at[1]-t.at[1]),hypot(q.at[0]-t.at[0],q.at[1]-t.at[1])));
        let code=near.iter().find(|(_,x)|code_parts(&x.text).is_some()||size_text(&x.text)).map(|(i,_)|*i);let size=near.iter().find(|(_,x)|size_text(&x.text)).map(|(i,_)|*i);
        let door=near.iter().any(|(_,x)|["ドア","ﾄﾞｱ","扉","戸"].iter().any(|s|x.text.contains(s)));let win=code.is_some_and(|i|window_code(&texts[i].text));
        Tag{t:i,code,size,kind:if door{"door"}else if win{"window"}else{tk},why:if door{ev("表記にドア/戸","표기에 도어/문")}else if win{ev(format!("品番 {}（サッシ）",texts[code.unwrap()].text),format!("품번 {}(새시)",texts[code.unwrap()].text))}else{ev(format!("番号 {}",t.text),format!("번호 {}",t.text))},found:false}
    })).collect();
    let mut pairs=vec![];for (ti,t) in tags.iter().enumerate(){for(fi,f)in found.iter().enumerate(){let d=rect_dist(f.b,texts[t.t].at);if d<=2600.0{pairs.push((ti,fi,d));}}}pairs.sort_by(|p,q|cmp(p.2,q.2));
    for(ti,fi,_)in pairs{if tags[ti].found||found[fi].tag.is_some(){continue;}tags[ti].found=true;found[fi].tag=Some(ti);}
    let mut used=HashSet::new();let(mut win,mut slide,mut swing)=(0,0,0);
    for f in &mut found{
        let ti=f.tag.map(|i|&tags[i]);if let Some(ti)=ti{
            if f.ty=="door-swing"&&ti.kind=="window"{f.evidence.push(ev(format!("番号 {} は窓表記だが円弧あり → 扉",texts[ti.t].text),format!("번호 {}는 창 표기지만 원호 있음 → 문",texts[ti.t].text)));f.conf-=0.1;}
            else{if ti.kind!=f.kind{f.kind=ti.kind;f.ty=if ti.kind=="window"{"window"}else{"door-sliding"};}else{f.conf+=0.1;}f.evidence.push(ti.why.clone());}
        }
        let name=if let Some(ti)=ti{texts[ti.t].text.clone()}else if f.ty=="door-swing"{swing+=1;format!("swing{}",swing)}else if f.kind=="window"{win+=1;format!("win{}",win)}else{slide+=1;format!("slide{}",slide)};
        let id=unique(format!("opening:{}",name),&mut used);let short=&id[8..];let width=f.geo.as_ref().map(|g|round(g.u1-g.u0));let arc=f.arc.map(|i|&arcs[i]);let code=ti.and_then(|t|t.code);
        let ja=if f.kind=="window"{"窓"}else if f.ty=="door-sliding"{"引戸"}else{"扉"};let conf=round(f.conf.max(0.2).min(if office{0.95}else{0.6})*100.0)/100.0;
        let mut p=Obj::new().with("type",f.ty).with("tag",text_value(&texts,code,"text")).with("code",code_of(code.map(|i|texts[i].text.as_str())))
            .with("tagTextId",text_value(&texts,code,"id")).with("idTextId",text_value(&texts,ti.map(|t|t.t),"id")).with("sizeTextId",text_value(&texts,ti.and_then(|t|t.size),"id"))
            .with("textLayer",ti.map(|t|Value::from(texts[t.t].layer.clone()))).with("textAt",text_value(&texts,ti.map(|t|t.code.unwrap_or(t.t)),"at")).with("textH",ti.map(|t|Value::from(texts[t.t].h)))
            .with("spanApprox",width.or_else(||arc.map(|a|round(a.r)))).with("width",width).with("lineIds",strs(f.ids.iter().take(200).cloned())).with("evidence",f.evidence.clone());
        if let Some(g)=&f.geo{p.set("axis",if g.ax==0{"x"}else{"y"});p.set("u0",g.u0);p.set("u1",g.u1);p.set("v0",g.v0);p.set("v1",g.v1);p.set("outward",g.outward);p.set("centre",(g.u0+g.u1)/2.0);}
        if let Some(a)=arc{p.set("hinge",pt(a.c));p.set("leaf",round(a.r));p.set("clearWidth",round(a.r-40.0));p.set("arcId",a.id.as_str());p.set("note","有効幅 ≈ 扉幅 − 扉厚40（推定）");}
        let label=format!("{} {}",ja,short);out.push(object(id,f.kind,label,bv(f.b),conf,p));
    }
    for ti in tags.iter().filter(|t|!t.found){let t=&texts[ti.t];let code=ti.code.map(|i|&texts[i]);
        let tb=[t.at[0]-300.0,t.at[1]-t.h*2.5,t.at[0]+len(&t.text).max(code.map_or(0,|c|len(&c.text))) as f64*t.h*0.6+300.0,t.at[1]+t.h*1.8];
        let near:Vec<_>=lines.iter().filter(|l|(!office||open.contains(&l.layer))&&hypot((l.a[0]+l.b[0])/2.0-(tb[0]+tb[2])/2.0,(l.a[1]+l.b[1])/2.0-(tb[1]+tb[3])/2.0)<1600.0).collect();
        let body=bbox(near.iter().flat_map(|l|[l.a,l.b]));let id=unique(format!("opening:{}",t.text),&mut used);let label=format!("{} {}",if ti.kind=="window"{"窓"}else{"扉"},&id[8..]);
        out.push(object(id,ti.kind,label,bv(body.map_or(tb,|b|union(b,tb))),(if office{0.8f64}else{0.5f64}).min(if body.is_some()&&code.is_some(){0.8}else{0.5}),
            Obj::new().with("type",if ti.kind=="window"{"window"}else{"door"}).with("tag",text_value(&texts,ti.code,"text")).with("code",code_of(code.map(|c|c.text.as_str())))
                .with("tagTextId",text_value(&texts,ti.code,"id")).with("idTextId",t.id.as_str()).with("sizeTextId",text_value(&texts,ti.size,"id")).with("textLayer",t.layer.as_str())
                .with("textAt",pt(code.unwrap_or(t).at)).with("textH",t.h).with("spanApprox",body.map(|b|round(max(b[2]-b[0],b[3]-b[1]))))
                .with("lineIds",strs(near.iter().take(80).map(|l|l.id.clone()))).with("evidence",vec![ti.why.clone(),ev("線形は未確認（表記のみ）","선형 미확인(표기만)")])));
    }
    let mut cols=vec![];let col_lines:Vec<_>=lines.iter().filter(|l|!office||l.layer==col_layer).collect();
    let diag:Vec<_>=col_lines.iter().copied().filter(|l|axis(l).is_none()&&((l.b[0]-l.a[0]).abs()-(l.b[1]-l.a[1]).abs()).abs()<3.0).collect();
    let solids:Vec<_>=doc.entities.iter().filter(|e|if office{e.layer()==col_layer}else{in_group(e)}).filter_map(|e|if let Rec::Solid(s)=&e.rec{let ps:Vec<_>=s.p.iter().map(|p|m(e,*p)).collect();Some((e.id.clone(),[ps.iter().fold(0.0,|a,p|a+p[0])/ps.len() as f64,ps.iter().fold(0.0,|a,p|a+p[1])/ps.len() as f64]))}else{None}).collect();
    let hs:Vec<_>=col_lines.iter().copied().filter(|l|axis(l)==Some(0)).map(|l|(l,l.a[0].min(l.b[0]),l.a[0].max(l.b[0]),l.a[1])).filter(|h|h.2-h.1>=85.0&&h.2-h.1<=135.0).collect();
    for (hi,h) in hs.iter().enumerate(){for (ki,k) in hs.iter().enumerate(){let s=h.2-h.1;if ki==hi||(k.1-h.1).abs()>3.0||(k.2-h.2).abs()>3.0||(k.3-h.3-s).abs()>3.0{continue;}
        let c=[(h.1+h.2)/2.0,h.3+s/2.0];let ds:Vec<_>=diag.iter().filter(|d|hypot((d.a[0]+d.b[0])/2.0-c[0],(d.a[1]+d.b[1])/2.0-c[1])<10.0).collect();let so:Vec<_>=solids.iter().filter(|x|hypot(x.1[0]-c[0],x.1[1]-c[1])<10.0).collect();
        let sides:Vec<_>=col_lines.iter().filter(|l|axis(l)==Some(1)&&(hypot(l.b[0]-l.a[0],l.b[1]-l.a[1])-s).abs()<3.0&&((l.a[1]+l.b[1])/2.0-c[1]).abs()<3.0&&((l.a[0]-c[0]).abs()-s/2.0).abs()<3.0).collect();
        if !office&&ds.is_empty(){continue;}let mut ids=vec![h.0.id.clone(),k.0.id.clone()];ids.extend(sides.iter().map(|l|l.id.clone()));ids.extend(ds.iter().map(|l|l.id.clone()));ids.extend(so.iter().map(|x|x.0.clone()));
        add_col(&mut cols,c,round(s),ids,!ds.is_empty()||!so.is_empty(),"lines",None);
    }}
    for e in doc.entities.iter().filter(|e|if office{e.layer()==col_layer}else{in_group(e)}){let Rec::Block(b)=&e.rec else{continue;};
        let kids=doc.blocks.iter().find(|d|matches!(&d.rec,Rec::List(l) if l.number as f64==b.number as f64)).and_then(|d|d.children.as_deref()).unwrap_or(&[]);
        let kb=bbox(kids.iter().filter_map(|k|if let Rec::Sen(s)=&k.rec{Some([s.start,s.end])}else{None}).flatten());let Some(kb)=kb else{continue;};
        let sx=b.scale_x.abs()*scale(e);let sy=b.scale_y.abs()*scale(e);let w=(kb[2]-kb[0])*sx;let hh=(kb[3]-kb[1])*sy;if (w-hh).abs()>3.0||w<85.0||w>135.0{continue;}
        let hatched=kids.iter().any(|k|matches!(k.rec,Rec::Solid(_)))||kids.iter().any(|k|matches!(&k.rec,Rec::Sen(s) if (s.start[0]-s.end[0]).abs()>0.1&&(s.start[1]-s.end[1]).abs()>0.1));if !office&&!hatched{continue;}
        let at=m(e,b.at);add_col(&mut cols,[at[0]+(kb[0]+kb[2])/2.0*sx,at[1]+(kb[1]+kb[3])/2.0*sy],round(w),vec![],hatched,"block",Some(e));
    }
    cols.sort_by(|p,q|cmp(q.c[1],p.c[1]).then_with(||cmp(p.c[0],q.c[0])));
    for (i,k) in cols.into_iter().enumerate(){let conf=if office{if k.hatched{0.85}else{0.7}}else{0.45};let mut ids=HashSet::new();let line_ids:Vec<_>=k.ids.into_iter().filter(|s|ids.insert(s.clone())).collect();
        let mut evidence=vec![ev(format!("□{}{}",js_number(k.size),if k.how=="block"{"（図形）"}else{""}),format!("□{}{}",js_number(k.size),if k.how=="block"{"(블록)"}else{""}))];
        if office{evidence.push(ev("柱レイヤ 1:2","기둥 레이어 1:2"));}
        if k.hatched{evidence.push(ev("×印/塗り","×표시/채움"));}
        out.push(object(format!("column:C{}",i+1),"column",format!("柱 C{}",i+1),bv(grow([k.c[0],k.c[1],k.c[0],k.c[1]],k.size/2.0)),conf,
            Obj::new().with("at",pt(k.c)).with("size",k.size).with("lineIds",strs(line_ids)).with("blockId",k.block_id).with("blockLayer",k.block_layer).with("blockPen",k.block_pen).with("hatched",k.hatched).with("evidence",evidence)));
    }
    for t in texts.iter().filter(|t|mark(&t.text)&&code_parts(&t.text).is_none()&&tag_kind(&t.text).is_none()){
        out.push(object(format!("mark:{}-{}",t.text,t.id),"mark",format!("記号 {}",t.text),bv([t.at[0]-200.0,t.at[1]-200.0,t.at[0]+len(&t.text) as f64*t.h*0.6+200.0,t.at[1]+t.h+200.0]),0.5,Obj::new().with("text",t.text.as_str()).with("textId",t.id.as_str())));
    }out
}
