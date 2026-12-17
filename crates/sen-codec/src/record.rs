//! Entity records (CData* Serialize, jww-schema.mjs): typed structs read and written in the file's field order.
//! Doubles are kept as they were read, so NaN payloads re-encode bit for bit without a side table.

use super::archive::{JStr, Reader, Writer};
use super::Diagnostic;
use sen_core::error::{fail_with, R};

#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash)]
pub enum Cls { Sen, Enko, Ten, Moji, Sunpou, Solid, Block, List }

impl Cls {
    pub fn name(self) -> &'static str {
        match self { Cls::Sen => "CDataSen", Cls::Enko => "CDataEnko", Cls::Ten => "CDataTen", Cls::Moji => "CDataMoji",
            Cls::Sunpou => "CDataSunpou", Cls::Solid => "CDataSolid", Cls::Block => "CDataBlock", Cls::List => "CDataList" }
    }
    pub fn of(name: &str) -> Option<Cls> {
        Some(match name { "CDataSen" => Cls::Sen, "CDataEnko" => Cls::Enko, "CDataTen" => Cls::Ten, "CDataMoji" => Cls::Moji,
            "CDataSunpou" => Cls::Sunpou, "CDataSolid" => Cls::Solid, "CDataBlock" => Cls::Block, "CDataList" => Cls::List, _ => return None })
    }
    pub fn type_name(self) -> &'static str {
        match self { Cls::Sen => "JwwSen", Cls::Enko => "JwwEnko", Cls::Ten => "JwwTen", Cls::Moji => "JwwMoji",
            Cls::Sunpou => "JwwSunpou", Cls::Solid => "JwwSolid", Cls::Block => "JwwBlock", Cls::List => "JwwDataList" }
    }
    pub fn kind(self) -> &'static str {
        match self { Cls::Sen => "line", Cls::Enko => "arc", Cls::Ten => "point", Cls::Moji => "text", Cls::Sunpou => "dimension",
            Cls::Solid => "solid", Cls::Block => "block", Cls::List => "blockDefinition" }
    }
    pub const ALL: [Cls; 8] = [Cls::Sen, Cls::Enko, Cls::Ten, Cls::Moji, Cls::Sunpou, Cls::Solid, Cls::Block, Cls::List];
}

#[derive(Clone, Debug, PartialEq)]
pub struct Base { pub group: u32, pub pen_style: u8, pub pen_color: u16, pub pen_width: Option<u16>, pub layer: u16, pub glayer: u16, pub sflg: u16 }

#[derive(Clone, Debug, PartialEq)]
pub struct Sen { pub b: Base, pub start: [f64; 2], pub end: [f64; 2] }
#[derive(Clone, Debug, PartialEq)]
pub struct Enko { pub b: Base, pub center: [f64; 2], pub radius: f64, pub start: f64, pub sweep: f64, pub tilt: f64, pub flatness: f64, pub full: u32 }
#[derive(Clone, Debug, PartialEq)]
pub struct Ten { pub b: Base, pub at: [f64; 2], pub kariten: u32, pub symbol: Option<(u32, f64, f64)> }
#[derive(Clone, Debug, PartialEq)]
pub struct Moji { pub b: Base, pub start: [f64; 2], pub end: [f64; 2], pub shu: u32, pub size_x: f64, pub size_y: f64, pub kankaku: f64, pub degrees: f64, pub font: JStr, pub text: JStr }
#[derive(Clone, Debug, PartialEq)]
pub struct Sxf { pub mode: u16, pub sen_ho1: Sen, pub sen_ho2: Sen, pub ten1: Ten, pub ten2: Ten, pub ten_ho1: Ten, pub ten_ho2: Ten }
#[derive(Clone, Debug, PartialEq)]
pub struct Sunpou { pub b: Base, pub sen: Sen, pub moji: Moji, pub sxf: Option<Sxf> }
#[derive(Clone, Debug, PartialEq)]
pub struct Solid { pub b: Base, pub p: [[f64; 2]; 4], pub color: Option<u32> }
#[derive(Clone, Debug, PartialEq)]
pub struct Block { pub b: Base, pub at: [f64; 2], pub scale_x: f64, pub scale_y: f64, pub rotation: f64, pub number: u32 }
#[derive(Clone, Debug, PartialEq)]
pub struct List { pub b: Base, pub number: i32, pub reffered: i32, pub time: u32, pub name: JStr }

#[derive(Clone, Debug, PartialEq)]
pub enum Rec { Sen(Sen), Enko(Enko), Ten(Ten), Moji(Moji), Sunpou(Box<Sunpou>), Solid(Solid), Block(Block), List(List) }

impl Rec {
    pub fn cls(&self) -> Cls {
        match self { Rec::Sen(_) => Cls::Sen, Rec::Enko(_) => Cls::Enko, Rec::Ten(_) => Cls::Ten, Rec::Moji(_) => Cls::Moji,
            Rec::Sunpou(_) => Cls::Sunpou, Rec::Solid(_) => Cls::Solid, Rec::Block(_) => Cls::Block, Rec::List(_) => Cls::List }
    }
    pub fn base(&self) -> &Base {
        match self { Rec::Sen(x) => &x.b, Rec::Enko(x) => &x.b, Rec::Ten(x) => &x.b, Rec::Moji(x) => &x.b, Rec::Sunpou(x) => &x.b,
            Rec::Solid(x) => &x.b, Rec::Block(x) => &x.b, Rec::List(x) => &x.b }
    }
    pub fn base_mut(&mut self) -> &mut Base {
        match self { Rec::Sen(x) => &mut x.b, Rec::Enko(x) => &mut x.b, Rec::Ten(x) => &mut x.b, Rec::Moji(x) => &mut x.b, Rec::Sunpou(x) => &mut x.b,
            Rec::Solid(x) => &mut x.b, Rec::Block(x) => &mut x.b, Rec::List(x) => &mut x.b }
    }
}

// ---- read ---------------------------------------------------------------------------------------------------------------

pub struct Ctx<'d> { pub version: u32, pub diags: &'d mut Vec<Diagnostic> }

impl Ctx<'_> {
    #[inline]
    fn f64(&mut self, r: &mut Reader, name: &'static str) -> R<f64> {
        let at = r.o;
        let v = f64::from_bits(r.f64_bits()?);
        if v.is_nan() { self.diags.push(Diagnostic::NanField { field: name.to_owned(), offset: at }); }
        Ok(v)
    }
    fn pt(&mut self, r: &mut Reader, x: &'static str, y: &'static str) -> R<[f64; 2]> { Ok([self.f64(r, x)?, self.f64(r, y)?]) }
}

fn base(r: &mut Reader, version: u32) -> R<Base> {
    Ok(Base { group: r.u32()?, pen_style: r.u8()?, pen_color: r.u16()?, pen_width: if version >= 351 { Some(r.u16()?) } else { None },
        layer: r.u16()?, glayer: r.u16()?, sflg: r.u16()? })
}
fn sen(r: &mut Reader, c: &mut Ctx) -> R<Sen> {
    Ok(Sen { b: base(r, c.version)?, start: c.pt(r, "m_start_x", "m_start_y")?, end: c.pt(r, "m_end_x", "m_end_y")? })
}
fn ten(r: &mut Reader, c: &mut Ctx) -> R<Ten> {
    let b = base(r, c.version)?;
    let at = c.pt(r, "m_start_x", "m_start_y")?;
    let kariten = r.u32()?;
    let symbol = if b.pen_style == 100 { Some((r.u32()?, c.f64(r, "m_radKaitenKaku")?, c.f64(r, "m_dBairitsu")?)) } else { None };
    Ok(Ten { b, at, kariten, symbol })
}
fn moji(r: &mut Reader, c: &mut Ctx) -> R<Moji> {
    Ok(Moji { b: base(r, c.version)?, start: c.pt(r, "m_start_x", "m_start_y")?, end: c.pt(r, "m_end_x", "m_end_y")?, shu: r.u32()?,
        size_x: c.f64(r, "m_dSizeX")?, size_y: c.f64(r, "m_dSizeY")?, kankaku: c.f64(r, "m_dKankaku")?, degrees: c.f64(r, "m_degKakudo")?,
        font: r.cstring()?, text: r.cstring()? })
}

/// One record body of class `cls` (a CDataList without its child list: the caller reads that).
pub fn read_rec(cls: Cls, r: &mut Reader, c: &mut Ctx) -> R<Rec> {
    Ok(match cls {
        Cls::Sen => Rec::Sen(sen(r, c)?),
        Cls::Enko => {
            let b = base(r, c.version)?;
            Rec::Enko(Enko { b, center: c.pt(r, "m_start_x", "m_start_y")?, radius: c.f64(r, "m_dHankei")?, start: c.f64(r, "m_radKaishiKaku")?,
                sweep: c.f64(r, "m_radEnkoKaku")?, tilt: c.f64(r, "m_radKatamukiKaku")?, flatness: c.f64(r, "m_dHenpeiRitsu")?, full: r.u32()? })
        }
        Cls::Ten => Rec::Ten(ten(r, c)?),
        Cls::Moji => Rec::Moji(moji(r, c)?),
        Cls::Sunpou => {
            let b = base(r, c.version)?;
            let s = sen(r, c)?;
            let m = moji(r, c)?;
            let sxf = if c.version >= 420 {
                Some(Sxf { mode: r.u16()?, sen_ho1: sen(r, c)?, sen_ho2: sen(r, c)?, ten1: ten(r, c)?, ten2: ten(r, c)?, ten_ho1: ten(r, c)?, ten_ho2: ten(r, c)? })
            } else { None };
            Rec::Sunpou(Box::new(Sunpou { b, sen: s, moji: m, sxf }))
        }
        Cls::Solid => {
            let b = base(r, c.version)?;
            let p = [c.pt(r, "m_start_x", "m_start_y")?, c.pt(r, "m_end_x", "m_end_y")?, c.pt(r, "m_DPoint2_x", "m_DPoint2_y")?, c.pt(r, "m_DPoint3_x", "m_DPoint3_y")?];
            let color = if b.pen_color == 10 { Some(r.u32()?) } else { None };
            Rec::Solid(Solid { b, p, color })
        }
        Cls::Block => {
            let b = base(r, c.version)?;
            Rec::Block(Block { b, at: c.pt(r, "m_DPKijunTen_x", "m_DPKijunTen_y")?, scale_x: c.f64(r, "m_dBairitsuX")?, scale_y: c.f64(r, "m_dBairitsuY")?,
                rotation: c.f64(r, "m_radKaitenKaku")?, number: r.u32()? })
        }
        Cls::List => {
            let b = base(r, c.version)?;
            Rec::List(List { b, number: r.i32()?, reffered: r.i32()?, time: r.u32()?, name: r.cstring()? })
        }
    })
}

/// Walk Serialize's fields without constructing a Rec. NaNs and malformed text are accepted by read_rec too.
pub fn skip_rec(cls: Cls, r: &mut Reader, version: u32) -> R<()> {
    let b = base(r, version)?;
    match cls {
        Cls::Sen => r.skip_fields(8, 4)?,
        Cls::Enko => { r.skip_fields(8, 7)?; r.u32()?; }
        Cls::Ten => {
            r.skip_fields(8, 2)?; r.u32()?;
            if b.pen_style == 100 { r.u32()?; r.skip_fields(8, 2)?; }
        }
        Cls::Moji => {
            r.skip_fields(8, 4)?; r.u32()?; r.skip_fields(8, 4)?;
            r.skip_cstring()?; r.skip_cstring()?;
        }
        Cls::Sunpou => {
            skip_rec(Cls::Sen, r, version)?; skip_rec(Cls::Moji, r, version)?;
            if version >= 420 {
                r.u16()?;
                for cls in [Cls::Sen, Cls::Sen, Cls::Ten, Cls::Ten, Cls::Ten, Cls::Ten] { skip_rec(cls, r, version)?; }
            }
        }
        Cls::Solid => { r.skip_fields(8, 8)?; if b.pen_color == 10 { r.u32()?; } }
        Cls::Block => { r.skip_fields(8, 5)?; r.u32()?; }
        Cls::List => { r.skip_fields(4, 3)?; r.skip_cstring()?; }
    }
    Ok(())
}

// ---- write ----------------------------------------------------------------------------------------------------------------

pub struct WCtx { pub version: u32, pub prefer_unicode: bool }

fn w_base(w: &mut Writer, b: &Base, c: &WCtx) -> R<()> {
    w.u32(b.group); w.u8(b.pen_style); w.u16(b.pen_color);
    if c.version >= 351 { w.u16(b.pen_width.ok_or_else(|| sen_core::error::Fail::with("E_JWW_FIELD", "m_nPenWidth"))?); }
    w.u16(b.layer); w.u16(b.glayer); w.u16(b.sflg);
    Ok(())
}
#[inline] fn w_f(w: &mut Writer, v: f64) { w.f64_bits(v.to_bits()); }
#[inline] fn w_pt(w: &mut Writer, p: &[f64; 2]) { w_f(w, p[0]); w_f(w, p[1]); }
fn w_sen(w: &mut Writer, s: &Sen, c: &WCtx) -> R<()> { w_base(w, &s.b, c)?; w_pt(w, &s.start); w_pt(w, &s.end); Ok(()) }
fn w_ten(w: &mut Writer, t: &Ten, c: &WCtx) -> R<()> {
    w_base(w, &t.b, c)?; w_pt(w, &t.at); w.u32(t.kariten);
    if t.b.pen_style == 100 {
        let (code, rot, scale) = t.symbol.ok_or_else(|| sen_core::error::Fail::with("E_JWW_FIELD", "m_nCode"))?;
        w.u32(code); w_f(w, rot); w_f(w, scale);
    }
    Ok(())
}
fn w_moji(w: &mut Writer, m: &Moji, c: &WCtx) -> R<()> {
    w_base(w, &m.b, c)?; w_pt(w, &m.start); w_pt(w, &m.end); w.u32(m.shu);
    w_f(w, m.size_x); w_f(w, m.size_y); w_f(w, m.kankaku); w_f(w, m.degrees);
    w.bytes(&m.font.bytes(c.prefer_unicode)); w.bytes(&m.text.bytes(c.prefer_unicode));
    Ok(())
}

/// Body bytes of one record (no class tag, no child list of a CDataList).
pub fn write_rec(w: &mut Writer, rec: &Rec, c: &WCtx) -> R<()> {
    match rec {
        Rec::Sen(s) => w_sen(w, s, c)?,
        Rec::Enko(e) => {
            w_base(w, &e.b, c)?; w_pt(w, &e.center);
            for v in [e.radius, e.start, e.sweep, e.tilt, e.flatness] { w_f(w, v); }
            w.u32(e.full);
        }
        Rec::Ten(t) => w_ten(w, t, c)?,
        Rec::Moji(m) => w_moji(w, m, c)?,
        Rec::Sunpou(s) => {
            w_base(w, &s.b, c)?; w_sen(w, &s.sen, c)?; w_moji(w, &s.moji, c)?;
            if c.version >= 420 {
                let x = s.sxf.as_ref().ok_or_else(|| sen_core::error::Fail::with("E_JWW_FIELD", "m_bSxfMode"))?;
                w.u16(x.mode); w_sen(w, &x.sen_ho1, c)?; w_sen(w, &x.sen_ho2, c)?;
                for t in [&x.ten1, &x.ten2, &x.ten_ho1, &x.ten_ho2] { w_ten(w, t, c)?; }
            }
        }
        Rec::Solid(s) => {
            w_base(w, &s.b, c)?;
            for p in &s.p { w_pt(w, p); }
            if s.b.pen_color == 10 { w.u32(s.color.ok_or_else(|| sen_core::error::Fail::with("E_JWW_FIELD", "m_Color"))?); }
        }
        Rec::Block(b) => {
            w_base(w, &b.b, c)?; w_pt(w, &b.at); w_f(w, b.scale_x); w_f(w, b.scale_y); w_f(w, b.rotation); w.u32(b.number);
        }
        Rec::List(l) => {
            w_base(w, &l.b, c)?; w.i32(l.number); w.i32(l.reffered); w.u32(l.time); w.bytes(&l.name.bytes(c.prefer_unicode));
        }
    }
    Ok(())
}

pub fn unknown_class<T>(name: &str, at: usize) -> R<T> { fail_with("E_JWW_UNKNOWN_CLASS", format!("{} at {}", name, at)) }
