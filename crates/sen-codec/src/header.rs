//! The JWW file header (native/codec/jww-schema.mjs HEADER), interpreted from the same declarative layout. The header is
//! never edited: the engine writes the source bytes back. Reading collects every field by name (array fields flattened in
//! read order, e.g. m_aanLay[g][l] at g*16+l) for the few that commands use, and records NaN doubles as JS does.

use super::archive::{JStr, Reader};
use super::Diagnostic;
use sen_core::error::R;
use std::collections::HashMap;

#[derive(Clone, Copy)]
pub enum T { Str, U32, F64 }

pub enum H {
    F(T, &'static [&'static str]),
    Rep(usize, &'static [H]),
    When(fn(u32) -> bool, &'static [H], &'static [H]),
}
use H::*;
use T::*;

fn v223(v: u32) -> bool { v >= 223 }
fn v225(v: u32) -> bool { v >= 225 }
fn v230(v: u32) -> bool { v >= 230 }
fn v300(v: u32) -> bool { v >= 300 }
fn below300(v: u32) -> bool { v < 300 }
fn v420(v: u32) -> bool { v >= 420 }

pub static HEADER: &[H] = &[
    F(Str, &["m_strMemo"]), F(U32, &["m_nZumen", "m_nWriteGLay"]),
    Rep(16, &[F(U32, &["m_anGLay", "m_anWriteLay"]), F(F64, &["m_adScale"]), F(U32, &["m_anGLayProtect"]),
        Rep(16, &[F(U32, &["m_aanLay", "m_aanLayProtect"])])]),
    Rep(14, &[F(U32, &["dummy1"])]),
    F(U32, &["m_lnSunpou1", "m_lnSunpou2", "m_lnSunpou3", "m_lnSunpou4", "m_lnSunpou5", "dummy2", "nWid"]),
    F(F64, &["m_DPPrtGenten_x", "m_DPPrtGenten_y", "m_dPrtBairitsu"]), F(U32, &["m_nPrtSet", "m_nMemoriMode"]),
    F(F64, &["m_dMemoriHyoujiMin", "m_dMemoriX", "m_dMemoriY", "m_DpMemoriKijunTen_x", "m_DpMemoriKijunTen_y"]),
    Rep(16, &[Rep(16, &[F(Str, &["m_aStrLayName"])])]), Rep(16, &[F(Str, &["m_aStrGLayName"])]),
    F(F64, &["m_dKageLevel", "m_dKageIdo"]), F(U32, &["m_nKage9_15JiFlg"]), F(F64, &["m_dKabeKageLevel"]),
    When(v300, &[F(F64, &["m_dTenkuuZuLevel", "m_dTenkuuZuEnkoR"])], &[]),
    F(U32, &["m_nMMTani3D"]), F(F64, &["m_dBairitsu", "m_DPGenten_x", "m_DPGenten_y", "m_dHanniBairitsu", "m_DPHanniGenten_x", "m_DPHanniGenten_y"]),
    When(v300, &[Rep(8, &[F(F64, &["m_dZoomJumpBairitsu", "m_DPZoomJumpGenten_x", "m_DPZoomJumpGenten_y"]), F(U32, &["m_nZoomJumpGLay"])])], &[]),
    When(below300, &[Rep(4, &[F(F64, &["m_dZoomJumpBairitsu", "m_DPZoomJumpGenten_x", "m_DPZoomJumpGenten_y"])])], &[]),
    When(v300, &[F(F64, &["dDm1", "dDm2", "dDm3"]), F(U32, &["dummy3"]), F(F64, &["dDm4", "dDm5", "m_dMojiBG"]), F(U32, &["m_nMojiBG"])], &[]),
    Rep(10, &[F(F64, &["m_adFukusenSuuchi"])]), F(F64, &["m_dRyoygawaFukusenTomeDe"]),
    Rep(10, &[F(U32, &["m_aPenColor", "m_anPenWidth"])]),
    Rep(10, &[F(U32, &["m_aPrtPenColor", "m_anPrtPenWidth"]), F(F64, &["m_adPrtTenHankei"])]),
    Rep(8, &[F(U32, &["m_alLType", "m_anTokushuSenUintDot", "m_anTokushuSenPich", "m_anPrtTokushuSenPich"])]),
    Rep(5, &[F(U32, &["m_alLType_Rnd", "m_anRandSenWide_Rnd", "m_anTokushuSenPich_Rnd", "m_anPrtRandSenWide_Rnd", "m_anPrtTokushuSenPich_Rnd"])]),
    Rep(4, &[F(U32, &["m_alLType_Double", "m_anTokushuSenUintDot_Double", "m_anTokushuSenPich_Double", "m_anPrtTokushuSenPich_Double"])]),
    F(U32, &["m_nDrawGamenTen", "m_nDrawPrtTen", "m_nBitMapFirstDraw", "m_nGyakuDraw", "m_nGyakuSearch", "m_nColorPrint",
        "m_nLayJunPrint", "m_nColJunPrint", "m_nPrtRenzoku", "m_nPrtKyoutsuuGray", "m_nPrtDispOnlyNonDraw"]),
    When(v223, &[F(U32, &["m_lnDrawTime", "nEyeInit", "m_dEye_H_Ichi_1", "m_dEye_H_Ichi_2", "m_dEye_H_Ichi_3"]),
        F(F64, &["m_dEye_Z_Ichi_1", "m_dEye_Y_Ichi_1", "m_dEye_Z_Ichi_2", "m_dEye_Y_Ichi_2", "m_dEye_V_Ichi_3"])], &[]),
    When(v225, &[F(F64, &["m_dSenNagasaSnpou", "m_dBoxSunpouX", "m_dBoxSunpouY", "m_dEnHankeiSnpou"])], &[]),
    When(v230, &[F(U32, &["m_nSolidNinniColor", "m_SolidColor"])], &[]),
    When(v420, &[
        Rep(257, &[F(U32, &["m_aPenColor_SXF", "m_anPenWidth_SXF"])]),
        Rep(257, &[F(Str, &["m_astrUDColorName_SXF"]), F(U32, &["m_aPrtPenColor_SXF", "m_anPrtPenWidth_SXF"]), F(F64, &["m_adPrtTenHankei_SXF"])]),
        Rep(33, &[F(U32, &["m_alLType_SXF", "m_anTokushuSenUintDot_SXF", "m_anTokushuSenPich_SXF", "m_anPrtTokushuSenPich_SXF"])]),
        Rep(33, &[F(Str, &["m_astrUDLTypeName_SXF"]), F(U32, &["m_anUDLTypeSegment_SXF"]), Rep(10, &[F(F64, &["m_aadUDLTypePitch_SXF"])])])], &[]),
    Rep(10, &[F(F64, &["m_adMojiX", "m_adMojiY", "m_adMojiD"]), F(U32, &["m_anMojiCol"])]),
    F(F64, &["m_dMojiSizeX", "m_dMojiSizeY", "m_dMojiKankaku"]), F(U32, &["m_nMojiColor", "m_nMojiShu"]),
    F(F64, &["m_dMojiSeiriGyouKan", "m_dMojiSeiriSuu"]), F(U32, &["m_nMojiKijunZureOn"]),
    Rep(3, &[F(F64, &["m_adMojiKijunZureX"])]), Rep(3, &[F(F64, &["m_adMojiKijunZureY"])]),
];

#[derive(Clone, Debug)]
pub enum HVal { U32(u32), F64(u64), Str(JStr) }

/// Every header field by name, in read order.
#[derive(Clone, Debug, Default)]
pub struct Header {
    pub fields: HashMap<&'static str, Vec<HVal>>,
}

fn clean_header_name(s: &str) -> &str {
    let s = s.split('\0').next().unwrap_or(s);
    if s.contains('\u{FFFD}') { "" } else { s }
}

impl Header {
    pub fn u32(&self, name: &str, i: usize) -> u32 {
        match self.fields.get(name).and_then(|v| v.get(i)) { Some(HVal::U32(x)) => *x, _ => 0 }
    }
    pub fn f64(&self, name: &str, i: usize) -> f64 {
        match self.fields.get(name).and_then(|v| v.get(i)) { Some(HVal::F64(x)) => f64::from_bits(*x), _ => 0.0 }
    }
    pub fn str(&self, name: &str, i: usize) -> &str {
        match self.fields.get(name).and_then(|v| v.get(i)) { Some(HVal::Str(s)) => &s.text, _ => "" }
    }
    pub fn memo(&self) -> &str { self.str("m_strMemo", 0) }
    pub fn layer_name(&self, g: usize, l: usize) -> &str { clean_header_name(self.str("m_aStrLayName", g * 16 + l)) }
    pub fn group_name(&self, g: usize) -> &str { clean_header_name(self.str("m_aStrGLayName", g)) }
    pub fn scale(&self, g: usize) -> f64 { self.f64("m_adScale", g) }
    pub fn layer_state(&self, g: usize, l: usize) -> u32 { self.u32("m_aanLay", g * 16 + l) }
    pub fn layer_protect(&self, g: usize, l: usize) -> u32 { self.u32("m_aanLayProtect", g * 16 + l) }
    pub fn group_state(&self, g: usize) -> u32 { self.u32("m_anGLay", g) }
    pub fn write_group(&self) -> u32 { self.u32("m_nWriteGLay", 0) }
    pub fn write_layer(&self, g: usize) -> u32 { self.u32("m_anWriteLay", g) }
}

fn key_of(name: &str, idx: &[usize]) -> String {
    if idx.is_empty() { return name.to_owned(); }
    let mut s = String::from(name);
    for i in idx { s.push('['); s.push_str(&i.to_string()); s.push(']'); }
    s
}

pub fn read_header(r: &mut Reader, version: u32, diags: &mut Vec<Diagnostic>) -> R<Header> {
    let mut h = Header::default();
    let mut idx = Vec::with_capacity(4);
    read(HEADER, &mut h, r, version, &mut idx, diags)?;
    Ok(h)
}

/// The same version-gated schema, without field maps, strings or diagnostics.
pub fn skip_header(r: &mut Reader, version: u32) -> R<()> { skip(HEADER, r, version) }
fn skip(spec: &[H], r: &mut Reader, version: u32) -> R<()> {
    for node in spec {
        match node {
            Rep(n, body) => for _ in 0..*n { skip(body, r, version)?; },
            When(test, then, otherwise) => skip(if test(version) { then } else { otherwise }, r, version)?,
            F(Str, names) => for _ in *names { r.skip_cstring()?; },
            F(t, names) => r.skip_fields(if matches!(t, U32) { 4 } else { 8 }, names.len())?,
        }
    }
    Ok(())
}

fn read(spec: &[H], h: &mut Header, r: &mut Reader, version: u32, idx: &mut Vec<usize>, diags: &mut Vec<Diagnostic>) -> R<()> {
    for node in spec {
        match node {
            Rep(n, body) => for i in 0..*n { idx.push(i); read(body, h, r, version, idx, diags)?; idx.pop(); },
            When(test, then, otherwise) => read(if test(version) { then } else { otherwise }, h, r, version, idx, diags)?,
            F(t, names) => for name in names.iter() {
                let v = match t {
                    Str => HVal::Str(r.cstring()?),
                    U32 => HVal::U32(r.u32()?),
                    F64 => {
                        let at = r.o;
                        let bits = r.f64_bits()?;
                        if f64::from_bits(bits).is_nan() { diags.push(Diagnostic::NanField { field: key_of(name, idx), offset: at }); }
                        HVal::F64(bits)
                    }
                };
                h.fields.entry(name).or_default().push(v);
            },
        }
    }
    Ok(())
}
