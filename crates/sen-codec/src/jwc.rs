//! Full record-level DOS JW_CAD `.jwc` (`jw_cad(c)data`) lossless codec and bidirectional `.jwc <-> .jww` bridge.
//!
//! Layout compatibility:
//! - `fixed2421_f32`: 40-byte signature with `f` at offset 22 -> 2,421-byte fixed header (`f32 × 16` scales)
//! - `fixed2389_u16`: 40-byte signature with `.` at offset 22 -> 2,389-byte fixed header (`u16 × 16` scales)
//! - Body records: lines (22 B), arcs (32 B), texts (24 B), CP932 string pool (DOS far pointers),
//!   points (12 B), and 2,304-byte CP932 layer/group name table at EOF.

use crate::archive::{decode_cp932, encode_cp932, JStr};
use crate::builder::{blank_jww_with_spec, JwwGroupSpec, JwwHeaderSpec, JwwLayerSpec, JwwMojiPreset};
use crate::record::{Base, Enko, Moji, Rec, Sen, Ten};
use crate::view;
use crate::{count_entities, decode, encode, Entity};
use sen_core::error::{fail_with, R};
use sen_core::fsx::sha256_hex;
use sen_core::json::{Obj, Value};
use std::borrow::Cow;
use std::f64::consts::{PI, TAU};

const JWW_SIG: &[u8] = b"JwwData.";
pub const JWC_SIGNATURE: &[u8; 13] = b"jw_cad(c)data";
const DEFAULT_SIGNATURE: &[u8; 40] = b"jw_cad(c)data.......a.f.m...............";
const VARIANT_OFFSET: usize = 22;

const CSV_OFFSETS: [usize; 3] = [200, 400, 600];
const CSV_LENGTH: usize = 199;
const TEMPORARY_X: usize = 800;
const TEMPORARY_Y: usize = 1204;
const TEMPORARY_LAYER: usize = 1608;
const TEMPORARY_SLOTS: usize = 101;
const TEXT_STYLES: usize = 1709;
const SCALES: usize = 1797;
const NAMES_LENGTH: usize = 2304;
const LAYER_NAME_LEN: usize = 8;
const GROUP_NAME_LEN: usize = 16;

const LINE_LEN: usize = 22;
const ARC_LEN: usize = 32;
const TEXT_LEN: usize = 24;
const POINT_LEN: usize = 12;

const EXTENT: f64 = 518.0;
const MAX_RECORDS: usize = 1_000_000;
const MAX_POOL: usize = 0xffff;
const MAX_VISITS: usize = 4 * MAX_RECORDS;
const DEFAULT_FONT: &str = "ＭＳ ゴシック";

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum CadFormat {
    Jww,
    Jwc,
}

impl CadFormat {
    pub fn as_str(self) -> &'static str {
        match self {
            CadFormat::Jww => "jww",
            CadFormat::Jwc => "jwc",
        }
    }
}

pub fn detect_format(bytes: &[u8]) -> R<CadFormat> {
    if bytes.starts_with(JWW_SIG) {
        Ok(CadFormat::Jww)
    } else if bytes.starts_with(JWC_SIGNATURE) {
        Ok(CadFormat::Jwc)
    } else {
        fail_with(
            "E_CAD_FORMAT",
            "unsupported CAD signature (expected JwwData. or jw_cad(c)data)",
        )
    }
}

/// Physical paper sheet dimensions `(name, width_mm, height_mm)` for JWC/JWW codes `0..=4`.
pub fn paper_dimensions(code: u32) -> (&'static str, f64, f64) {
    match code {
        0 => ("A0", 1189.0, 841.0),
        1 => ("A1", 841.0, 594.0),
        2 => ("A2", 594.0, 420.0),
        3 => ("A3", 420.0, 297.0),
        4 => ("A4", 297.0, 210.0),
        _ => ("A3", 420.0, 297.0),
    }
}

/// Encode UTF-8 text into bounded CP932 bytes without splitting 2-byte characters.
/// Characters outside CP932 are replaced by `?`; returns `(bytes, lossy)`.
pub fn encode_cp932_lossy(text: &str, limit: usize) -> (Vec<u8>, bool) {
    let mut out = Vec::with_capacity(text.len().min(limit));
    let mut lossy = false;
    let mut buf = [0u8; 4];
    for ch in text.chars() {
        let s = ch.encode_utf8(&mut buf);
        let encoded = match encode_cp932(s) {
            Some(b) => b,
            None => {
                lossy = true;
                vec![b'?']
            }
        };
        if out.len() + encoded.len() > limit {
            lossy = true;
            break;
        }
        out.extend_from_slice(&encoded);
    }
    (out, lossy)
}

/// CP932 string container preserving original raw bytes (including post-NUL padding) while unmodified.
#[derive(Clone, Debug, PartialEq, Eq, Default)]
pub struct JwcString {
    pub text: String,
    raw: Vec<u8>,
}

impl JwcString {
    pub fn new(text: impl Into<String>) -> Self {
        Self {
            text: text.into(),
            raw: Vec::new(),
        }
    }

    pub fn from_bytes(raw: &[u8]) -> Self {
        let end = raw.iter().position(|&b| b == 0).unwrap_or(raw.len());
        Self {
            text: decode_cp932(&raw[..end]),
            raw: raw.to_vec(),
        }
    }

    fn slot(&self, length: usize) -> (Vec<u8>, bool) {
        if !self.raw.is_empty()
            && self.raw.len() == length
            && Self::from_bytes(&self.raw).text == self.text
        {
            return (self.raw.clone(), false);
        }
        let (mut bytes, lossy) = encode_cp932_lossy(&self.text, length.saturating_sub(1));
        bytes.resize(length, 0);
        (bytes, lossy)
    }

    fn pool_entry(&self) -> (Vec<u8>, bool) {
        if !self.raw.is_empty() && Self::from_bytes(&self.raw).text == self.text {
            return (self.raw.clone(), false);
        }
        let (mut bytes, lossy) = encode_cp932_lossy(&self.text, 255);
        bytes.push(0);
        (bytes, lossy)
    }
}

#[derive(Clone, Debug, PartialEq, Default)]
pub struct JwcLayer {
    pub edit: u8,
    pub visible: u8,
    pub name: JwcString,
}

#[derive(Clone, Debug, PartialEq, Default)]
pub struct JwcGroup {
    pub scale: f64,
    pub edit: u8,
    pub visible: u8,
    pub write_layer: u8,
    pub name: JwcString,
    pub layers: Vec<JwcLayer>,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Default)]
pub struct JwcTextStyle {
    pub color: u16,
    pub width: u16,
    pub height: u16,
    pub spacing: u16,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Default)]
pub struct JwcAttributes {
    pub style: u8,
    pub color: u8,
    pub layer: u8,
    pub spare: u8,
    pub flags: u16,
}

#[derive(Clone, Debug, PartialEq, Default)]
pub struct JwcLine {
    pub start: [f32; 2],
    pub end: [f32; 2],
    pub attributes: JwcAttributes,
}

#[derive(Clone, Debug, PartialEq, Default)]
pub struct JwcArc {
    pub center: [f32; 2],
    pub radius: f32,
    pub flatness: u16,
    pub start: i32,
    pub end: i32,
    pub tilt: i32,
    pub attributes: JwcAttributes,
}

#[derive(Clone, Debug, PartialEq, Default)]
pub struct JwcText {
    pub start: [f32; 2],
    pub end: [f32; 2],
    pub style: u8,
    pub layer: u8,
    pub flags: u16,
    pub content: JwcString,
}

#[derive(Clone, Debug, PartialEq, Default)]
pub struct JwcPoint {
    pub position: [f32; 2],
    pub layer: u8,
    pub color: u8,
    pub flags: u16,
}

#[derive(Clone, Debug, PartialEq, Default)]
pub struct JwcTemporaryPoint {
    pub position: [f32; 2],
    pub layer: u8,
}

#[derive(Clone, Debug, PartialEq)]
pub struct JwcFile {
    pub float_scales: bool,
    pub paper_size: u32,
    pub write_group: u8,
    pub write_layer: u8,
    pub groups: Vec<JwcGroup>,
    pub text_styles: Vec<JwcTextStyle>,
    pub temporary_points: Vec<JwcTemporaryPoint>,
    pub lines: Vec<JwcLine>,
    pub arcs: Vec<JwcArc>,
    pub texts: Vec<JwcText>,
    pub points: Vec<JwcPoint>,
    fixed: Vec<u8>,
    initial_paper_size: Option<u32>,
}

fn jwc_err(msg: impl Into<String>) -> sen_core::error::Fail {
    sen_core::error::Fail::with("E_JWC_FORMAT", msg.into())
}

#[inline]
fn f32_at(bytes: &[u8], at: usize) -> f32 {
    f32::from_le_bytes([bytes[at], bytes[at + 1], bytes[at + 2], bytes[at + 3]])
}

#[inline]
fn u16_at(bytes: &[u8], at: usize) -> u16 {
    u16::from_le_bytes([bytes[at], bytes[at + 1]])
}

#[inline]
fn u32_at(bytes: &[u8], at: usize) -> u32 {
    u32::from_le_bytes([bytes[at], bytes[at + 1], bytes[at + 2], bytes[at + 3]])
}

fn put_f32(bytes: &mut [u8], at: usize, value: f32, force: bool) {
    if force || f32_at(bytes, at) != value {
        bytes[at..at + 4].copy_from_slice(&value.to_le_bytes());
    }
}

fn put_u16(bytes: &mut [u8], at: usize, value: u16) {
    bytes[at..at + 2].copy_from_slice(&value.to_le_bytes());
}

fn put_xy(out: &mut Vec<u8>, pt: [f32; 2]) {
    out.extend_from_slice(&pt[0].to_le_bytes());
    out.extend_from_slice(&pt[1].to_le_bytes());
}

fn put_attributes(out: &mut Vec<u8>, a: &JwcAttributes) {
    out.extend_from_slice(&[a.style, a.color, a.layer, a.spare]);
    out.extend_from_slice(&a.flags.to_le_bytes());
}

fn csv_fields(fixed: &[u8], block: usize) -> Vec<String> {
    let start = CSV_OFFSETS[block];
    let data = &fixed[start..start + CSV_LENGTH];
    let end = data.iter().position(|&b| b == 0).unwrap_or(data.len());
    String::from_utf8_lossy(&data[..end])
        .split(',')
        .map(|s| s.trim().to_string())
        .collect()
}

fn far_pointer(text: &str) -> Option<u32> {
    let (seg, off) = text.split_once(':')?;
    if seg.len() != 4 || off.len() != 4 {
        return None;
    }
    let s = u32::from_str_radix(seg, 16).ok()?;
    let o = u32::from_str_radix(off, 16).ok()?;
    Some((s << 16) | o)
}

fn far_pointer_text(val: u32) -> String {
    format!("{:04x}:{:04x}", val >> 16, val & 0xffff)
}

fn number_text(value: f64) -> String {
    if value.fract() == 0.0 && value.abs() < 1e9 {
        format!("{}", value as i64)
    } else {
        format!("{value}")
    }
}

fn patch_csv(fixed: &mut [u8], block: usize, updates: &[(usize, String)]) {
    let mut fields = csv_fields(fixed, block);
    let mut changed = false;
    let same = |cur: &str, val: &str| {
        cur == val
            || matches!((cur.parse::<f64>(), val.parse::<f64>()), (Ok(a), Ok(b)) if a == b)
            || matches!((far_pointer(cur), far_pointer(val)), (Some(a), Some(b)) if a == b)
    };
    for (idx, val) in updates {
        if fields.len() <= *idx {
            fields.resize(*idx + 1, "0".into());
        }
        if !same(&fields[*idx], val) {
            fields[*idx] = val.clone();
            changed = true;
        }
    }
    if !changed {
        return;
    }
    let text = fields.join(",");
    let start = CSV_OFFSETS[block];
    let slot = &mut fixed[start..start + CSV_LENGTH];
    let len = text.len().min(CSV_LENGTH - 1);
    slot[..len].copy_from_slice(&text.as_bytes()[..len]);
    slot[len] = 0;
    slot[len + 1..].fill(b' ');
}

fn angle_radians(raw: i32) -> f64 {
    (f64::from(raw) / 65536.0).to_radians()
}

impl JwcFile {
    pub fn edit_flags_offset(float_scales: bool) -> usize {
        SCALES + if float_scales { 64 } else { 32 }
    }

    pub fn visible_flags_offset(float_scales: bool) -> usize {
        Self::edit_flags_offset(float_scales) + 272
    }

    pub fn write_layers_offset(float_scales: bool) -> usize {
        Self::visible_flags_offset(float_scales) + 272
    }

    pub fn header_length(float_scales: bool) -> usize {
        Self::write_layers_offset(float_scales) + 16
    }

    pub fn profile(&self) -> &'static str {
        if self.float_scales {
            "fixed2421_f32"
        } else {
            "fixed2389_u16"
        }
    }

    /// Create a clean blank JWC document (A3, 1:100 or specified scale).
    pub fn new_with_scale(scale: f64, float_scales: bool) -> Self {
        let scale = if scale.is_finite() && scale > 0.0 {
            scale
        } else {
            100.0
        };
        let mut fixed = vec![0u8; Self::header_length(float_scales)];
        fixed[..DEFAULT_SIGNATURE.len()].copy_from_slice(DEFAULT_SIGNATURE);
        fixed[VARIANT_OFFSET] = if float_scales { b'f' } else { b'.' };
        fixed[40] = b'\r';
        fixed[41] = b'\n';
        fixed[104..199].fill(b' ');
        fixed[199] = b'\n';

        let csv_defaults = [
            "0,0,0,0,0,3,2,1,1,100,0,3,2,1,0,0,5,10,20,1,2,3,4,5,6,5,5,259,183.150,0,518,0",
            "0.5,0.0,3.0,15.0,1,1,0,0,0,2,0.0,0.0,0.0,0.0,0.0,0.0,0,0,0,1000.000,100.000,200.000,300.000,400.000,500.000,0,0,1",
            "4000:0000,4000:0000,0,0,1,0,0,1,0,0,1,0,0,1,0,0,1,36,-23.45,1.5,0,-1,14,0",
        ];
        for (block, text) in csv_defaults.iter().enumerate() {
            let start = CSV_OFFSETS[block];
            fixed[start..start + text.len()].copy_from_slice(text.as_bytes());
            fixed[start + text.len()] = 0;
            fixed[start + text.len() + 1..start + CSV_LENGTH].fill(b' ');
            fixed[start + CSV_LENGTH] = b'\n';
        }

        let wl = Self::write_layers_offset(float_scales);
        for g in 0..16 {
            fixed[wl + g] = (g as u8) << 4;
        }
        let text_styles = [
            (0, 0, 0),
            (1, 20, 0),
            (1, 25, 0),
            (2, 30, 5),
            (2, 40, 5),
            (3, 50, 5),
            (3, 60, 5),
            (4, 70, 10),
            (4, 80, 10),
            (5, 90, 10),
            (5, 100, 10),
        ]
        .iter()
        .map(|&(color, size, spacing)| JwcTextStyle {
            color,
            width: size,
            height: size,
            spacing,
        })
        .collect();

        let groups = (0..16)
            .map(|_| JwcGroup {
                scale,
                edit: 1,
                visible: 1,
                write_layer: 0,
                name: JwcString::default(),
                layers: vec![
                    JwcLayer {
                        edit: 1,
                        visible: 1,
                        name: JwcString::default(),
                    };
                    16
                ],
            })
            .collect();

        Self {
            float_scales,
            paper_size: 3,
            write_group: 0,
            write_layer: 0,
            groups,
            text_styles,
            temporary_points: Vec::new(),
            lines: Vec::new(),
            arcs: Vec::new(),
            texts: Vec::new(),
            points: Vec::new(),
            fixed,
            initial_paper_size: Some(3),
        }
    }

    pub fn new() -> Self {
        Self::new_with_scale(1.0, true)
    }

    /// Decode a DOS JW_CAD `.jwc` file into typed records plus preserved fixed-header bytes.
    pub fn read(bytes: &[u8]) -> R<Self> {
        if !bytes.starts_with(JWC_SIGNATURE) {
            return Err(jwc_err("missing jw_cad(c)data signature"));
        }
        if bytes.len() < DEFAULT_SIGNATURE.len() {
            return Err(jwc_err("truncated JWC header signature"));
        }
        let float_scales = match bytes[VARIANT_OFFSET] {
            b'f' => true,
            b'.' => false,
            other => {
                return Err(jwc_err(format!(
                    "unsupported JWC scale variant byte: {:?}",
                    char::from(other)
                )))
            }
        };
        let header_len = Self::header_length(float_scales);
        let fixed = bytes
            .get(..header_len)
            .ok_or_else(|| jwc_err("truncated JWC fixed header"))?
            .to_vec();
        if [199usize, 399, 599, 799].iter().any(|&at| fixed[at] != b'\n') {
            return Err(jwc_err("invalid JWC fixed header LF delimiters"));
        }

        let csv0 = csv_fields(&fixed, 0);
        let csv2 = csv_fields(&fixed, 2);
        let count_field = |idx: usize| -> R<usize> {
            let v = csv0.get(idx).and_then(|s| s.parse::<usize>().ok());
            v.filter(|n| *n <= MAX_RECORDS)
                .ok_or_else(|| jwc_err(format!("invalid CSV0 count field {idx}")))
        };

        let (line_cnt, arc_cnt, text_cnt, point_cnt, temp_cnt) = (
            count_field(0)?,
            count_field(1)?,
            count_field(2)?,
            count_field(3)?,
            count_field(4)?,
        );
        if temp_cnt >= TEMPORARY_SLOTS {
            return Err(jwc_err("temporary point count exceeds 100 slots"));
        }
        let write = count_field(10)?;
        let paper_size = count_field(11)? as u32;

        let pool_start = csv2
            .first()
            .and_then(|s| far_pointer(s))
            .ok_or_else(|| jwc_err("invalid CSV2 pool_start DOS pointer"))?;
        let pool_end = csv2
            .get(1)
            .and_then(|s| far_pointer(s))
            .ok_or_else(|| jwc_err("invalid CSV2 pool_end DOS pointer"))?;
        let pool_len = pool_end
            .checked_sub(pool_start)
            .map(|n| n as usize)
            .filter(|n| *n <= MAX_POOL)
            .ok_or_else(|| jwc_err("invalid JWC string pool bounds"))?;

        let lines_at = header_len;
        let arcs_at = lines_at + line_cnt * LINE_LEN;
        let texts_at = arcs_at + arc_cnt * ARC_LEN;
        let pool_at = texts_at + text_cnt * TEXT_LEN;
        let points_at = pool_at + pool_len;
        let names_at = points_at + point_cnt * POINT_LEN;
        if bytes.len() != names_at + NAMES_LENGTH {
            return Err(jwc_err(format!(
                "file length {} does not match expected {} from record counts",
                bytes.len(),
                names_at + NAMES_LENGTH
            )));
        }

        let names = &bytes[names_at..];
        let edit_off = Self::edit_flags_offset(float_scales);
        let vis_off = Self::visible_flags_offset(float_scales);
        let wl_off = Self::write_layers_offset(float_scales);

        let groups = (0..16)
            .map(|g| {
                let scale = if float_scales {
                    f64::from(f32_at(&fixed, SCALES + 4 * g))
                } else {
                    f64::from(u16_at(&fixed, SCALES + 2 * g))
                };
                let layers = (0..16)
                    .map(|l| {
                        let idx = 16 + 16 * g + l;
                        let nat = LAYER_NAME_LEN * (16 * g + l);
                        JwcLayer {
                            edit: fixed[edit_off + idx],
                            visible: fixed[vis_off + idx],
                            name: JwcString::from_bytes(&names[nat..nat + LAYER_NAME_LEN]),
                        }
                    })
                    .collect();
                let gat = LAYER_NAME_LEN * 256 + GROUP_NAME_LEN * g;
                JwcGroup {
                    scale,
                    edit: fixed[edit_off + g],
                    visible: fixed[vis_off + g],
                    write_layer: fixed[wl_off + g] & 0x0f,
                    name: JwcString::from_bytes(&names[gat..gat + GROUP_NAME_LEN]),
                    layers,
                }
            })
            .collect();

        let text_styles = (0..11)
            .map(|i| JwcTextStyle {
                color: u16_at(&fixed, TEXT_STYLES + 2 * i),
                width: u16_at(&fixed, TEXT_STYLES + 22 + 2 * i),
                height: u16_at(&fixed, TEXT_STYLES + 44 + 2 * i),
                spacing: u16_at(&fixed, TEXT_STYLES + 66 + 2 * i),
            })
            .collect();

        let temporary_points = (1..=temp_cnt)
            .map(|i| JwcTemporaryPoint {
                position: [
                    f32_at(&fixed, TEMPORARY_X + 4 * i),
                    f32_at(&fixed, TEMPORARY_Y + 4 * i),
                ],
                layer: fixed[TEMPORARY_LAYER + i],
            })
            .collect();

        let xy = |at: usize| [f32_at(bytes, at), f32_at(bytes, at + 4)];
        let attrs = |at: usize| JwcAttributes {
            style: bytes[at],
            color: bytes[at + 1],
            layer: bytes[at + 2],
            spare: bytes[at + 3],
            flags: u16_at(bytes, at + 4),
        };

        let mut lines = Vec::with_capacity(line_cnt);
        for i in 0..line_cnt {
            let at = lines_at + i * LINE_LEN;
            lines.push(JwcLine {
                start: xy(at),
                end: xy(at + 8),
                attributes: attrs(at + 16),
            });
        }

        let mut arcs = Vec::with_capacity(arc_cnt);
        for i in 0..arc_cnt {
            let at = arcs_at + i * ARC_LEN;
            arcs.push(JwcArc {
                center: xy(at),
                radius: f32_at(bytes, at + 8),
                flatness: u16_at(bytes, at + 12),
                start: u32_at(bytes, at + 14) as i32,
                end: u32_at(bytes, at + 18) as i32,
                tilt: u32_at(bytes, at + 22) as i32,
                attributes: attrs(at + 26),
            });
        }

        let pool = &bytes[pool_at..points_at];
        let references: Vec<usize> = (0..text_cnt)
            .map(|i| u32_at(bytes, texts_at + i * TEXT_LEN + 16).wrapping_sub(pool_start) as usize)
            .collect();
        let mut texts = Vec::with_capacity(text_cnt);
        for i in 0..text_cnt {
            let at = texts_at + i * TEXT_LEN;
            let begin = references[i];
            let finish = references.get(i + 1).copied().unwrap_or(pool.len());
            let prev = if i == 0 { 0 } else { references[i - 1] };
            if begin < prev || finish < begin || finish > pool.len() || (i == 0 && begin != 0) {
                return Err(jwc_err("JWC text string pool pointers out of order"));
            }
            let slot = &pool[begin..finish];
            if !slot.contains(&0) {
                return Err(jwc_err("JWC text pool entry missing NUL terminator"));
            }
            texts.push(JwcText {
                start: xy(at),
                end: xy(at + 8),
                style: bytes[at + 20],
                layer: bytes[at + 21],
                flags: u16_at(bytes, at + 22),
                content: JwcString::from_bytes(slot),
            });
        }
        if text_cnt == 0 && !pool.is_empty() {
            return Err(jwc_err("non-empty JWC string pool with zero text records"));
        }

        let mut points = Vec::with_capacity(point_cnt);
        for i in 0..point_cnt {
            let at = points_at + i * POINT_LEN;
            points.push(JwcPoint {
                position: xy(at),
                layer: bytes[at + 8],
                color: bytes[at + 9],
                flags: u16_at(bytes, at + 10),
            });
        }

        Ok(Self {
            float_scales,
            paper_size,
            write_group: ((write >> 4) as u8) & 0x0f,
            write_layer: (write as u8) & 0x0f,
            groups,
            text_styles,
            temporary_points,
            lines,
            arcs,
            texts,
            points,
            fixed,
            initial_paper_size: Some(paper_size),
        })
    }

    /// Serialize back to `.jwc` binary format, preserving untouched fixed header slots and raw CP932 buffers.
    pub fn write(&self) -> R<Vec<u8>> {
        let float_scales = self.float_scales;
        let header_len = Self::header_length(float_scales);
        let mut fixed = self.fixed.clone();
        let relayout = fixed.len() != header_len;
        if relayout {
            fixed.resize(header_len, 0);
        }
        fixed[VARIANT_OFFSET] = if float_scales { b'f' } else { b'.' };

        let csv2 = csv_fields(&fixed, 2);
        let mut pool_start = csv2
            .first()
            .and_then(|s| far_pointer(s))
            .unwrap_or(0x4000_0000);
        let mut pool = Vec::new();
        let mut references = Vec::with_capacity(self.texts.len());
        let mut kept = 0usize;
        for text in &self.texts {
            let (raw, _) = text.content.pool_entry();
            if pool.len() + raw.len() > MAX_POOL {
                break;
            }
            references.push(pool_start.wrapping_add(pool.len() as u32));
            pool.extend_from_slice(&raw);
            kept += 1;
        }
        let off_end = (pool_start & 0xffff) as usize + pool.len();
        if pool_start.checked_add(pool.len() as u32).is_none() || off_end > MAX_POOL {
            for r in &mut references {
                *r = 0x4000_0000 + r.wrapping_sub(pool_start);
            }
            pool_start = 0x4000_0000;
            patch_csv(&mut fixed, 2, &[(0, far_pointer_text(pool_start))]);
        }

        let temp_count = self.temporary_points.len().min(TEMPORARY_SLOTS - 1);
        let write = (u32::from(self.write_group & 0x0f) << 4) | u32::from(self.write_layer & 0x0f);
        let write_scale = self
            .groups
            .get(usize::from(self.write_group & 0x0f))
            .map_or(1.0, |g| g.scale);

        let mut csv0 = vec![
            (0, self.lines.len().to_string()),
            (1, self.arcs.len().to_string()),
            (2, kept.to_string()),
            (3, self.points.len().to_string()),
            (4, temp_count.to_string()),
            (9, number_text(write_scale)),
            (10, write.to_string()),
            (11, self.paper_size.to_string()),
        ];

        let fields0 = csv_fields(&fixed, 0);
        let (_, width, height) = paper_dimensions(self.paper_size);
        let half = EXTENT / 2.0 * height / width;
        let current_half = fields0.get(28).and_then(|f| f.parse::<f64>().ok());
        if self.initial_paper_size != Some(self.paper_size) || current_half.is_none() {
            csv0.push((28, format!("{half:.3}")));
        }

        patch_csv(&mut fixed, 0, &csv0);
        patch_csv(
            &mut fixed,
            2,
            &[(1, far_pointer_text(pool_start.wrapping_add(pool.len() as u32)))],
        );

        let before_temp = csv_fields(&self.fixed, 0)
            .get(4)
            .and_then(|f| f.parse::<usize>().ok())
            .map_or(0, |n| n.min(TEMPORARY_SLOTS - 1));
        for i in 1..=temp_count.max(before_temp) {
            let pt = self.temporary_points.get(i - 1).filter(|_| i <= temp_count);
            let (x, y, layer) = pt.map_or((0.0, 0.0, 0), |p| (p.position[0], p.position[1], p.layer));
            put_f32(&mut fixed, TEMPORARY_X + 4 * i, x, pt.is_some());
            put_f32(&mut fixed, TEMPORARY_Y + 4 * i, y, pt.is_some());
            fixed[TEMPORARY_LAYER + i] = layer;
        }

        for (i, st) in self.text_styles.iter().take(11).enumerate() {
            put_u16(&mut fixed, TEXT_STYLES + 2 * i, st.color);
            put_u16(&mut fixed, TEXT_STYLES + 22 + 2 * i, st.width);
            put_u16(&mut fixed, TEXT_STYLES + 44 + 2 * i, st.height);
            put_u16(&mut fixed, TEXT_STYLES + 66 + 2 * i, st.spacing);
        }

        let edit_off = Self::edit_flags_offset(float_scales);
        let vis_off = Self::visible_flags_offset(float_scales);
        let wl_off = Self::write_layers_offset(float_scales);
        let mut names = vec![0u8; NAMES_LENGTH];

        for (g, group) in self.groups.iter().take(16).enumerate() {
            if float_scales {
                let current = f32_at(&fixed, SCALES + 4 * g);
                put_f32(
                    &mut fixed,
                    SCALES + 4 * g,
                    group.scale as f32,
                    f64::from(current) != group.scale,
                );
            } else {
                let current = u16_at(&fixed, SCALES + 2 * g);
                let target = group.scale.round().clamp(1.0, f64::from(u16::MAX)) as u16;
                if f64::from(current) != group.scale {
                    put_u16(&mut fixed, SCALES + 2 * g, target);
                }
            }
            fixed[edit_off + g] = group.edit;
            fixed[vis_off + g] = group.visible;
            let byte = &mut fixed[wl_off + g];
            if relayout || (*byte & 0x0f) != (group.write_layer & 0x0f) {
                *byte = ((g as u8) << 4) | (group.write_layer & 0x0f);
            }
            let (gname, _) = group.name.slot(GROUP_NAME_LEN);
            let gat = LAYER_NAME_LEN * 256 + GROUP_NAME_LEN * g;
            names[gat..gat + GROUP_NAME_LEN].copy_from_slice(&gname);

            for (l, layer) in group.layers.iter().take(16).enumerate() {
                let idx = 16 + 16 * g + l;
                fixed[edit_off + idx] = layer.edit;
                fixed[vis_off + idx] = layer.visible;
                let (lname, _) = layer.name.slot(LAYER_NAME_LEN);
                let nat = LAYER_NAME_LEN * (16 * g + l);
                names[nat..nat + LAYER_NAME_LEN].copy_from_slice(&lname);
            }
        }

        let mut out = fixed;
        out.reserve(
            self.lines.len() * LINE_LEN
                + self.arcs.len() * ARC_LEN
                + kept * TEXT_LEN
                + pool.len()
                + self.points.len() * POINT_LEN
                + NAMES_LENGTH,
        );

        for line in &self.lines {
            put_xy(&mut out, line.start);
            put_xy(&mut out, line.end);
            put_attributes(&mut out, &line.attributes);
        }
        for arc in &self.arcs {
            put_xy(&mut out, arc.center);
            out.extend_from_slice(&arc.radius.to_le_bytes());
            out.extend_from_slice(&arc.flatness.to_le_bytes());
            for ang in [arc.start, arc.end, arc.tilt] {
                out.extend_from_slice(&ang.to_le_bytes());
            }
            put_attributes(&mut out, &arc.attributes);
        }
        for (text, reference) in self.texts.iter().take(kept).zip(&references) {
            put_xy(&mut out, text.start);
            put_xy(&mut out, text.end);
            out.extend_from_slice(&reference.to_le_bytes());
            out.push(text.style);
            out.push(text.layer);
            out.extend_from_slice(&text.flags.to_le_bytes());
        }
        out.extend_from_slice(&pool);
        for point in &self.points {
            put_xy(&mut out, point.position);
            out.push(point.layer);
            out.push(point.color);
            out.extend_from_slice(&point.flags.to_le_bytes());
        }
        out.extend_from_slice(&names);
        Ok(out)
    }

    pub fn unit(&self) -> (f64, f64, f64) {
        let (_, width, height) = paper_dimensions(self.paper_size);
        let extent = csv_fields(&self.fixed, 0)
            .get(30)
            .and_then(|s| s.parse::<f64>().ok())
            .filter(|e| *e > 0.0)
            .unwrap_or(EXTENT);
        (width / extent, width, height)
    }

    /// Convert this `.jwc` file cleanly into a valid JWW v700 binary document in memory.
    /// Converts coordinates from bottom-left `width/extent` units into centered JWW paper `mm`
    /// while preserving paper size, 16 group scales, all 256 layer names/states, and all primitives.
    pub fn to_jww_bytes(&self) -> R<Vec<u8>> {
        let (unit, width, height) = self.unit();
        let paper = |p: [f32; 2]| -> [f64; 2] {
            [
                f64::from(p[0]) * unit - width / 2.0,
                f64::from(p[1]) * unit - height / 2.0,
            ]
        };

        let flag_state = |edit: u8, visible: u8, is_write: bool| -> u32 {
            match (visible & 1, edit & 1) {
                (0, _) => 0,
                (_, 0) => 1,
                _ if is_write => 3,
                _ => 2,
            }
        };

        let mut spec = JwwHeaderSpec::with_scale(1.0);
        spec.paper_size = if self.paper_size <= 4 { self.paper_size } else { 3 };
        spec.write_group = u32::from(self.write_group & 0x0f);

        for (g, grp) in self.groups.iter().take(16).enumerate() {
            let is_write_g = g == usize::from(self.write_group & 0x0f);
            let layers = std::array::from_fn(|l| {
                if let Some(ly) = grp.layers.get(l) {
                    let is_write_l = l == usize::from(grp.write_layer & 0x0f);
                    JwwLayerSpec {
                        state: flag_state(ly.edit, ly.visible, is_write_l),
                        protect: u32::from((ly.edit & 2) != 0),
                        name: ly.name.text.clone(),
                    }
                } else {
                    JwwLayerSpec::default()
                }
            });
            spec.groups[g] = JwwGroupSpec {
                state: flag_state(grp.edit, grp.visible, is_write_g),
                write_layer: u32::from(grp.write_layer & 0x0f),
                scale: if grp.scale.is_finite() && grp.scale > 0.0 {
                    grp.scale
                } else {
                    1.0
                },
                protect: u32::from((grp.edit & 2) != 0),
                name: grp.name.text.clone(),
                layers,
            };
        }

        for (i, preset) in spec.moji_presets.iter_mut().enumerate().take(10) {
            if let Some(st) = self.text_styles.get(i + 1) {
                *preset = JwwMojiPreset {
                    size_x: if st.width > 0 { f64::from(st.width) / 10.0 } else { 2.0 },
                    size_y: if st.height > 0 { f64::from(st.height) / 10.0 } else { 2.0 },
                    spacing: f64::from(st.spacing) / 10.0,
                    color: if st.color > 0 { u32::from(st.color) } else { 2 },
                };
            }
        }

        let base_jww = blank_jww_with_spec(700, &spec);
        let mut doc = decode(&base_jww, None)?;

        let mk_base = |style: u8, color: u8, layer_byte: u8| -> Base {
            Base {
                group: 0,
                pen_style: style,
                pen_color: u16::from(color),
                pen_width: Some(0),
                layer: u16::from(layer_byte & 0x0f),
                glayer: u16::from(layer_byte >> 4),
                sflg: 0,
            }
        };

        let mut entities = Vec::with_capacity(
            self.temporary_points.len()
                + self.lines.len()
                + self.arcs.len()
                + self.texts.len()
                + self.points.len(),
        );
        let mut next_id = 0usize;
        let mut push_rec = |rec: Rec| {
            entities.push(Entity {
                id: format!("e{next_id}"),
                rec,
                span: None,
                children: None,
            });
            next_id += 1;
        };

        for tp in &self.temporary_points {
            push_rec(Rec::Ten(Ten {
                b: mk_base(1, 2, tp.layer),
                at: paper(tp.position),
                kariten: 1,
                symbol: None,
            }));
        }

        for line in &self.lines {
            let a = &line.attributes;
            let style = (a.style & 0x0f).max(1);
            let color = a.color.max(1);
            push_rec(Rec::Sen(Sen {
                b: mk_base(style, color, a.layer),
                start: paper(line.start),
                end: paper(line.end),
            }));
        }

        for arc in &self.arcs {
            let a = &arc.attributes;
            let style = (a.style & 0x0f).max(1);
            let color = a.color.max(1);
            let full = arc.start == arc.end;
            let start0 = angle_radians(arc.start);
            let start = if full {
                0.0
            } else if start0 > PI {
                start0 - TAU
            } else {
                start0
            };
            let sweep = if full {
                TAU
            } else {
                (angle_radians(arc.end) - start).rem_euclid(TAU)
            };
            let flatness = if arc.flatness == 0 {
                1.0
            } else {
                f64::from(arc.flatness) / 10000.0
            };
            push_rec(Rec::Enko(Enko {
                b: mk_base(style, color, a.layer),
                center: paper(arc.center),
                radius: f64::from(arc.radius) * unit,
                start,
                sweep,
                tilt: angle_radians(arc.tilt),
                flatness,
                full: u32::from(full),
            }));
        }

        for text in &self.texts {
            let start = paper(text.start);
            let end = paper(text.end);
            let (size_x, size_y, kankaku, col) = if text.style == 0 {
                let baseline = (end[0] - start[0]).hypot(end[1] - start[1]);
                let (bytes, _) = encode_cp932_lossy(&text.content.text, 4096);
                let byte_len = bytes.len().max(1);
                let sx = if baseline > 1e-6 {
                    2.0 * baseline / byte_len as f64
                } else {
                    2.5
                };
                let s0 = self.text_styles.first().copied().unwrap_or_default();
                let sy = if s0.width > 0 && s0.height > 0 {
                    sx * (f64::from(s0.height) / f64::from(s0.width))
                } else {
                    sx
                };
                let c = if s0.color > 0 { s0.color } else { 2 };
                (sx, sy, 0.0, c)
            } else {
                let st = self
                    .text_styles
                    .get(usize::from(text.style))
                    .copied()
                    .unwrap_or_default();
                let sx = if st.width > 0 { f64::from(st.width) / 10.0 } else { 2.0 };
                let sy = if st.height > 0 { f64::from(st.height) / 10.0 } else { 2.0 };
                let sp = f64::from(st.spacing) / 10.0;
                let c = if st.color > 0 { st.color } else { 2 };
                (sx, sy, sp, c)
            };
            let degrees = if (end[0] - start[0]).abs() < 1e-9 && (end[1] - start[1]).abs() < 1e-9 {
                0.0
            } else {
                (end[1] - start[1]).atan2(end[0] - start[0]).to_degrees()
            };
            push_rec(Rec::Moji(Moji {
                b: mk_base(1, col.min(255) as u8, text.layer),
                start,
                end,
                shu: u32::from(text.style),
                size_x,
                size_y,
                kankaku,
                degrees,
                font: JStr::new(DEFAULT_FONT),
                text: JStr::new(text.content.text.clone()),
            }));
        }

        for pt in &self.points {
            push_rec(Rec::Ten(Ten {
                b: mk_base(1, pt.color.max(1), pt.layer),
                at: paper(pt.position),
                kariten: 0,
                symbol: None,
            }));
        }

        doc.entities = entities;
        let out = encode(&doc, &base_jww)?;
        if count_entities(&out)? != doc.entities.len() {
            return fail_with("E_JWC_CONVERT", "converted JWW verification failed");
        }
        Ok(out)
    }

    /// Build a `.jwc` file from valid JWW binary bytes (expanding blocks, dimensions, and solids).
    pub fn from_jww_bytes(bytes: &[u8]) -> R<Self> {
        let doc = decode(bytes, None)?;
        if let Some(p) = &doc.partial {
            return fail_with("E_JWW_CODEC_PARTIAL", &p.message);
        }

        let mut file = Self::new();
        let zumen = doc.header.u32("m_nZumen", 0);
        file.paper_size = if zumen <= 4 { zumen } else { 0 };
        file.write_group = (doc.header.write_group() & 0x0f) as u8;
        file.initial_paper_size = Some(file.paper_size);

        let flags_from_state = |state: u32, protect: u32| -> (u8, u8) {
            let (mut edit, vis) = match state {
                0 => (1u8, 0u8),
                1 => (0u8, 1u8),
                _ => (1u8, 1u8),
            };
            if protect != 0 {
                edit |= 2;
            }
            (edit, vis)
        };

        for (g, target) in file.groups.iter_mut().enumerate().take(16) {
            let scale = doc.header.scale(g);
            target.scale = if scale.is_finite() && scale > 0.0 { scale } else { 1.0 };
            let (ge, gv) = flags_from_state(doc.header.group_state(g), doc.header.u32("m_anGLayProtect", g));
            target.edit = ge;
            target.visible = gv;
            target.write_layer = (doc.header.write_layer(g) & 0x0f) as u8;
            let gname = doc.header.group_name(g);
            if !gname.trim().is_empty() && gname != format!("グループ {g:X}") {
                target.name = JwcString::new(gname);
            }
            for (l, dst_layer) in target.layers.iter_mut().enumerate().take(16) {
                let (le, lv) = flags_from_state(doc.header.layer_state(g, l), doc.header.layer_protect(g, l));
                dst_layer.edit = le;
                dst_layer.visible = lv;
                let lname = doc.header.layer_name(g, l);
                if !lname.trim().is_empty() && !lname.eq_ignore_ascii_case(&format!("{g:X}-{l:X}")) {
                    dst_layer.name = JwcString::new(lname);
                }
            }
        }

        for i in 0..10 {
            let sx = doc.header.f64("m_adMojiX", i);
            let sy = doc.header.f64("m_adMojiY", i);
            let sp = doc.header.f64("m_adMojiD", i);
            let col = doc.header.u32("m_anMojiCol", i);
            if sx > 0.0 && sy > 0.0 {
                file.text_styles[i + 1] = JwcTextStyle {
                    color: (col.clamp(1, 9)) as u16,
                    width: (sx * 10.0).round().clamp(1.0, f64::from(u16::MAX)) as u16,
                    height: (sy * 10.0).round().clamp(1.0, f64::from(u16::MAX)) as u16,
                    spacing: (sp * 10.0).round().clamp(0.0, f64::from(u16::MAX)) as u16,
                };
            }
        }

        let (_, width, height) = paper_dimensions(file.paper_size);
        let mut block_defs = std::collections::HashMap::new();
        for b in &doc.blocks {
            if let Rec::List(l) = &b.rec {
                block_defs.entry(l.number).or_insert(b);
            }
        }

        struct ExportCtx<'a> {
            file: JwcFile,
            unit: f64,
            width: f64,
            height: f64,
            block_defs: std::collections::HashMap<i32, &'a Entity>,
            used_styles: [bool; 11],
            visits: usize,
        }

        type M = [f64; 6];
        const ID: M = [1.0, 0.0, 0.0, 1.0, 0.0, 0.0];
        let apply = |m: &M, x: f64, y: f64| -> (f64, f64) {
            (m[0] * x + m[2] * y + m[4], m[1] * x + m[3] * y + m[5])
        };
        let mul = |m: &M, n: &M| -> M {
            [
                m[0] * n[0] + m[2] * n[1],
                m[1] * n[0] + m[3] * n[1],
                m[0] * n[2] + m[2] * n[3],
                m[1] * n[2] + m[3] * n[3],
                m[0] * n[4] + m[2] * n[5] + m[4],
                m[1] * n[4] + m[3] * n[5] + m[5],
            ]
        };

        impl ExportCtx<'_> {
            fn to_jwc_pt(&self, m: &M, x: f64, y: f64) -> [f32; 2] {
                let px = m[0] * x + m[2] * y + m[4];
                let py = m[1] * x + m[3] * y + m[5];
                [
                    ((px + self.width / 2.0) * self.unit) as f32,
                    ((py + self.height / 2.0) * self.unit) as f32,
                ]
            }

            fn layer_byte(b: &Base) -> u8 {
                ((b.glayer as u8 & 0x0f) << 4) | (b.layer as u8 & 0x0f)
            }

            fn style_byte(pen_style: u8) -> u8 {
                match pen_style {
                    1..=9 => pen_style,
                    16..=19 => pen_style - 10,
                    31 => 1,
                    32 | 46 => 2,
                    33 => 3,
                    37 => 4,
                    34 | 40 => 5,
                    38 => 6,
                    35 | 36 | 39 | 41..=45 => 7,
                    _ => 1,
                }
            }

            fn color_byte(pen_color: u16) -> u8 {
                if (1..=9).contains(&pen_color) {
                    pen_color as u8
                } else {
                    2
                }
            }

            fn attrs(b: &Base, solid: bool) -> JwcAttributes {
                JwcAttributes {
                    style: if solid { 1 } else { Self::style_byte(b.pen_style) },
                    color: Self::color_byte(b.pen_color),
                    layer: Self::layer_byte(b),
                    spare: 0,
                    flags: 0,
                }
            }

            fn pick_text_style(&mut self, wanted: JwcTextStyle) -> u8 {
                if let Some(i) = (1..11).find(|&i| self.file.text_styles[i] == wanted) {
                    self.used_styles[i] = true;
                    return i as u8;
                }
                if let Some(i) = (1..11).find(|&i| !self.used_styles[i]) {
                    self.file.text_styles[i] = wanted;
                    self.used_styles[i] = true;
                    return i as u8;
                }
                (1..11)
                    .min_by_key(|&i| {
                        let s = &self.file.text_styles[i];
                        (i64::from(s.height) - i64::from(wanted.height)).abs() * 1000
                            + (i64::from(s.width) - i64::from(wanted.width)).abs()
                    })
                    .unwrap_or(1) as u8
            }

            fn push_line(&mut self, b: &Base, m: &M, a: [f64; 2], c: [f64; 2], solid: bool) {
                if self.file.lines.len() >= MAX_RECORDS {
                    return;
                }
                self.file.lines.push(JwcLine {
                    start: self.to_jwc_pt(m, a[0], a[1]),
                    end: self.to_jwc_pt(m, c[0], c[1]),
                    attributes: Self::attrs(b, solid),
                });
            }

            fn push_text(&mut self, t: &Moji, m: &M) {
                if t.text.text.is_empty() || self.file.texts.len() >= MAX_RECORDS {
                    return;
                }
                let scale = m[0].hypot(m[1]);
                let tenths = |v: f64| (v * scale * 10.0).round().clamp(0.0, f64::from(u16::MAX)) as u16;
                let wanted = JwcTextStyle {
                    color: u16::from(Self::color_byte(t.b.pen_color)),
                    width: tenths(t.size_x.abs()),
                    height: tenths(if t.size_y != 0.0 { t.size_y.abs() } else { 2.5 }),
                    spacing: tenths(t.kankaku),
                };
                let style = self.pick_text_style(wanted);
                let mut x2 = t.end[0];
                let mut y2 = t.end[1];
                if (x2 - t.start[0]).abs() < 1e-9 && (y2 - t.start[1]).abs() < 1e-9 {
                    let units = t.text.text.chars().count().max(1) as f64;
                    let len = (units * t.size_x.abs()).max(0.1);
                    let rad = t.degrees.to_radians();
                    x2 = t.start[0] + len * rad.cos();
                    y2 = t.start[1] + len * rad.sin();
                }
                self.file.texts.push(JwcText {
                    start: self.to_jwc_pt(m, t.start[0], t.start[1]),
                    end: self.to_jwc_pt(m, x2, y2),
                    style,
                    layer: Self::layer_byte(&t.b),
                    flags: 0,
                    content: JwcString::new(t.text.text.clone()),
                });
            }

            fn push_rec(&mut self, rec: &Rec, m: &M, depth: usize, mul: &dyn Fn(&M, &M) -> M, apply: &dyn Fn(&M, f64, f64) -> (f64, f64)) {
                self.visits += 1;
                if self.visits > MAX_VISITS {
                    return;
                }
                match rec {
                    Rec::Sen(s) => self.push_line(&s.b, m, s.start, s.end, false),
                    Rec::Enko(e) => {
                        let sx = m[0].hypot(m[1]);
                        let sy = m[2].hypot(m[3]);
                        let uniform = (sx - sy).abs() <= 1e-9 * sx.max(1.0)
                            && (m[0] * m[2] + m[1] * m[3]).abs() <= 1e-9 * (sx * sy).max(1.0);
                        if !uniform {
                            let segs = 64usize;
                            let sw = if e.full != 0 { TAU } else { e.sweep };
                            let st = if e.full != 0 { 0.0 } else { e.start };
                            let (cos_t, sin_t) = (e.tilt.cos(), e.tilt.sin());
                            let flat = if e.flatness > 0.0 { e.flatness } else { 1.0 };
                            let at = |t: f64| -> [f64; 2] {
                                let (x, y) = (e.radius * t.cos(), e.radius * flat * t.sin());
                                [e.center[0] + x * cos_t - y * sin_t, e.center[1] + x * sin_t + y * cos_t]
                            };
                            for i in 0..segs {
                                let a = at(st + sw * i as f64 / segs as f64);
                                let b = at(st + sw * (i + 1) as f64 / segs as f64);
                                self.push_line(&e.b, m, a, b, false);
                            }
                            return;
                        }
                        if self.file.arcs.len() >= MAX_RECORDS {
                            return;
                        }
                        let mirrored = m[0] * m[3] - m[1] * m[2] < 0.0;
                        let rot = m[1].atan2(m[0]);
                        let mut radius = e.radius;
                        let mut flat = if e.flatness.is_finite() && e.flatness > 0.0 { e.flatness } else { 1.0 };
                        let mut tilt = e.tilt;
                        let mut start = e.start;
                        let mut sweep = e.sweep;
                        if flat > 1.0 {
                            radius *= flat;
                            flat = 1.0 / flat;
                            tilt += PI / 2.0;
                            start -= PI / 2.0;
                        }
                        if mirrored {
                            tilt = -tilt;
                            start = -(start + sweep);
                        }
                        if sweep < 0.0 {
                            start += sweep;
                            sweep = -sweep;
                        }
                        let to_fixed = |rad: f64| -> i32 {
                            ((rad.rem_euclid(TAU).to_degrees()) * 65536.0).round() as i32 % (360 * 65536)
                        };
                        let full = e.full != 0 || sweep >= TAU - 1e-9;
                        let s_val = if full { 0 } else { to_fixed(start) };
                        let e_val = if full { 0 } else { to_fixed(start + sweep) };
                        self.file.arcs.push(JwcArc {
                            center: self.to_jwc_pt(m, e.center[0], e.center[1]),
                            radius: (radius * sx * self.unit) as f32,
                            flatness: (flat * 10000.0).round().clamp(1.0, 10000.0) as u16,
                            start: s_val,
                            end: if !full && e_val == s_val { (s_val + 1) % (360 * 65536) } else { e_val },
                            tilt: to_fixed(tilt + rot),
                            attributes: Self::attrs(&e.b, false),
                        });
                    }
                    Rec::Ten(p) => {
                        let pos = self.to_jwc_pt(m, p.at[0], p.at[1]);
                        let layer = Self::layer_byte(&p.b);
                        if p.kariten != 0 {
                            if self.file.temporary_points.len() < TEMPORARY_SLOTS - 1 {
                                self.file.temporary_points.push(JwcTemporaryPoint { position: pos, layer });
                            }
                        } else if self.file.points.len() < MAX_RECORDS {
                            self.file.points.push(JwcPoint {
                                position: pos,
                                layer,
                                color: Self::color_byte(p.b.pen_color),
                                flags: 0,
                            });
                        }
                    }
                    Rec::Moji(t) => self.push_text(t, m),
                    Rec::Sunpou(d) => {
                        self.push_line(&d.sen.b, m, d.sen.start, d.sen.end, false);
                        self.push_text(&d.moji, m);
                        if let Some(sxf) = &d.sxf {
                            self.push_line(&sxf.sen_ho1.b, m, sxf.sen_ho1.start, sxf.sen_ho1.end, false);
                            self.push_line(&sxf.sen_ho2.b, m, sxf.sen_ho2.start, sxf.sen_ho2.end, false);
                        }
                    }
                    Rec::Solid(s) => {
                        let pts = s.p;
                        let n = if pts[2] == pts[3] { 3 } else { 4 };
                        for i in 0..n {
                            self.push_line(&s.b, m, pts[i], pts[(i + 1) % n], true);
                        }
                    }
                    Rec::Block(k) => {
                        if depth >= 8 {
                            return;
                        }
                        if let Some(def) = self.block_defs.get(&(k.number as i32)).copied() {
                            let (c, s) = (k.rotation.cos(), k.rotation.sin());
                            let local: M = [
                                c * k.scale_x,
                                s * k.scale_x,
                                -s * k.scale_y,
                                c * k.scale_y,
                                k.at[0],
                                k.at[1],
                            ];
                            let next = mul(m, &local);
                            let _ = apply;
                            if next.iter().all(|v| v.is_finite()) {
                                for ch in def.children.as_deref().unwrap_or(&[]) {
                                    self.push_rec(&ch.rec, &next, depth + 1, mul, apply);
                                }
                            }
                        }
                    }
                    Rec::List(_) => {}
                }
            }
        }

        let mut ctx = ExportCtx {
            file,
            unit: EXTENT / width,
            width,
            height,
            block_defs,
            used_styles: [false; 11],
            visits: 0,
        };
        for e in &doc.entities {
            ctx.push_rec(&e.rec, &ID, 0, &mul, &apply);
        }
        Ok(ctx.file)
    }
}

impl Default for JwcFile {
    fn default() -> Self {
        Self::new()
    }
}

/// Normalize either `.jww` or `.jwc` bytes into JWW v700 bytes without copying `.jww` inputs.
pub fn normalize_to_jww_cow<'a>(bytes: &'a [u8]) -> R<Cow<'a, [u8]>> {
    match detect_format(bytes)? {
        CadFormat::Jww => Ok(Cow::Borrowed(bytes)),
        CadFormat::Jwc => Ok(Cow::Owned(JwcFile::read(bytes)?.to_jww_bytes()?)),
    }
}

/// Serialize internal JWW bytes to either `.jww` (passthrough verified) or `.jwc` based on `target_path`.
pub fn encode_jww_for_target(jww_bytes: &[u8], target_path: &str) -> R<Vec<u8>> {
    if target_path.to_ascii_lowercase().ends_with(".jwc") {
        let jwc = JwcFile::from_jww_bytes(jww_bytes)?;
        let out = jwc.write()?;
        let _ = JwcFile::read(&out)?;
        Ok(out)
    } else {
        let _ = count_entities(jww_bytes)?;
        Ok(jww_bytes.to_vec())
    }
}

pub fn inspect_jwc(bytes: &[u8]) -> R<Value> {
    let file = JwcFile::read(bytes)?;
    let roundtrip = file.write()?;
    let lossless = roundtrip == bytes;
    let hash = sha256_hex(bytes);
    let jww_bytes = file.to_jww_bytes()?;
    let jww_doc = decode(&jww_bytes, None)?;
    let (paper_name, _, _) = paper_dimensions(file.paper_size);

    let total_entities = file.lines.len()
        + file.arcs.len()
        + file.texts.len()
        + file.points.len()
        + file.temporary_points.len();

    let records = Obj::new()
        .with("lines", file.lines.len())
        .with("arcs", file.arcs.len())
        .with("texts", file.texts.len())
        .with("points", file.points.len())
        .with("temporaryPoints", file.temporary_points.len());

    Ok(Obj::new()
        .with("schema", "sen-inspect/1")
        .with("format", "jwc")
        .with("profile", file.profile())
        .with("lossless", lossless)
        .with("sourceHash", hash)
        .with("bytes", bytes.len())
        .with("paperCode", file.paper_size)
        .with("paperSize", paper_name)
        .with("entities", total_entities)
        .with("records", records)
        .with("layers", Value::Arr(view::header_layers(&jww_doc.header)))
        .into())
}

pub fn inspect_jww(bytes: &[u8]) -> R<Value> {
    let (header, entities, partial) = crate::inspect(bytes)?;
    let hash = sha256_hex(bytes);
    let version = if bytes.len() >= 12 {
        u32::from_le_bytes([bytes[8], bytes[9], bytes[10], bytes[11]])
    } else {
        0
    };
    Ok(Obj::new()
        .with("schema", "sen-inspect/1")
        .with("format", "jww")
        .with("lossless", partial.is_none())
        .with("sourceHash", hash)
        .with("bytes", bytes.len())
        .with("version", version)
        .with("entities", entities)
        .with("layers", Value::Arr(view::header_layers(&header)))
        .with("partial", view::partial_value(&partial))
        .into())
}

pub fn inspect_any(bytes: &[u8]) -> R<Value> {
    match detect_format(bytes)? {
        CadFormat::Jww => inspect_jww(bytes),
        CadFormat::Jwc => inspect_jwc(bytes),
    }
}
