//! Programmatic creation of clean, Jw_cad-compatible .jww documents from the declarative HEADER schema.

use crate::archive::{encode_cstring, Writer};
use crate::header::{H, HEADER, T};

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct JwwLayerSpec {
    pub state: u32,
    pub protect: u32,
    pub name: String,
}

impl Default for JwwLayerSpec {
    fn default() -> Self {
        Self {
            state: 1,
            protect: 0,
            name: String::new(),
        }
    }
}

#[derive(Clone, Debug, PartialEq)]
pub struct JwwGroupSpec {
    pub state: u32,
    pub write_layer: u32,
    pub scale: f64,
    pub protect: u32,
    pub name: String,
    pub layers: [JwwLayerSpec; 16],
}

impl JwwGroupSpec {
    pub fn with_scale(scale: f64) -> Self {
        let s = if scale.is_finite() && scale > 0.0 { scale } else { 100.0 };
        Self {
            state: 1,
            write_layer: 0,
            scale: s,
            protect: 0,
            name: String::new(),
            layers: std::array::from_fn(|_| JwwLayerSpec::default()),
        }
    }
}

impl Default for JwwGroupSpec {
    fn default() -> Self {
        Self::with_scale(100.0)
    }
}

#[derive(Clone, Copy, Debug, PartialEq)]
pub struct JwwMojiPreset {
    pub size_x: f64,
    pub size_y: f64,
    pub spacing: f64,
    pub color: u32,
}

impl Default for JwwMojiPreset {
    fn default() -> Self {
        Self {
            size_x: 3.0,
            size_y: 3.0,
            spacing: 0.0,
            color: 2,
        }
    }
}

#[derive(Clone, Debug, PartialEq)]
pub struct JwwHeaderSpec {
    pub memo: String,
    pub paper_size: u32,
    pub write_group: u32,
    pub groups: [JwwGroupSpec; 16],
    pub moji_presets: [JwwMojiPreset; 10],
}

impl JwwHeaderSpec {
    pub fn with_scale(scale: f64) -> Self {
        let s = if scale.is_finite() && scale > 0.0 { scale } else { 100.0 };
        let preset_sizes = [
            (2.0, 0.0, 1),
            (2.5, 0.0, 1),
            (3.0, 0.5, 2),
            (4.0, 0.5, 2),
            (5.0, 0.5, 3),
            (6.0, 0.5, 3),
            (7.0, 1.0, 4),
            (8.0, 1.0, 4),
            (9.0, 1.0, 5),
            (10.0, 1.0, 5),
        ];
        let moji_presets = std::array::from_fn(|i| {
            let (sz, sp, col) = preset_sizes[i];
            JwwMojiPreset {
                size_x: sz,
                size_y: sz,
                spacing: sp,
                color: col,
            }
        });
        Self {
            memo: String::new(),
            paper_size: 3,
            write_group: 0,
            groups: std::array::from_fn(|_| JwwGroupSpec::with_scale(s)),
            moji_presets,
        }
    }
}

impl Default for JwwHeaderSpec {
    fn default() -> Self {
        Self::with_scale(100.0)
    }
}

fn write_spec_field(w: &mut Writer, ty: T, name: &str, spec: &JwwHeaderSpec, idx: &[usize]) {
    match ty {
        T::Str => match name {
            "m_strMemo" => w.bytes(&encode_cstring(&spec.memo, false)),
            "m_aStrLayName" => {
                let g = idx.first().copied().unwrap_or(0).min(15);
                let l = idx.get(1).copied().unwrap_or(0).min(15);
                w.bytes(&encode_cstring(&spec.groups[g].layers[l].name, false));
            }
            "m_aStrGLayName" => {
                let g = idx.first().copied().unwrap_or(0).min(15);
                w.bytes(&encode_cstring(&spec.groups[g].name, false));
            }
            _ => w.u8(0),
        },
        T::U32 => {
            let v: u32 = match name {
                "m_nZumen" => spec.paper_size,
                "m_nWriteGLay" => spec.write_group.min(15),
                "m_anGLay" => {
                    let g = idx.first().copied().unwrap_or(0).min(15);
                    spec.groups[g].state
                }
                "m_anWriteLay" => {
                    let g = idx.first().copied().unwrap_or(0).min(15);
                    spec.groups[g].write_layer.min(15)
                }
                "m_anGLayProtect" => {
                    let g = idx.first().copied().unwrap_or(0).min(15);
                    spec.groups[g].protect
                }
                "m_aanLay" => {
                    let g = idx.first().copied().unwrap_or(0).min(15);
                    let l = idx.get(1).copied().unwrap_or(0).min(15);
                    spec.groups[g].layers[l].state
                }
                "m_aanLayProtect" => {
                    let g = idx.first().copied().unwrap_or(0).min(15);
                    let l = idx.get(1).copied().unwrap_or(0).min(15);
                    spec.groups[g].layers[l].protect
                }
                "m_anMojiCol" => {
                    let i = idx.first().copied().unwrap_or(0).min(9);
                    spec.moji_presets[i].color
                }
                "m_nMojiColor" => 2,
                "m_nDrawGamenTen" | "m_nDrawPrtTen" | "m_nColorPrint" => 1,
                _ => 0,
            };
            w.u32(v);
        }
        T::F64 => {
            let v: f64 = match name {
                "m_adScale" => {
                    let g = idx.first().copied().unwrap_or(0).min(15);
                    let s = spec.groups[g].scale;
                    if s.is_finite() && s > 0.0 { s } else { 1.0 }
                }
                "m_adMojiX" => {
                    let i = idx.first().copied().unwrap_or(0).min(9);
                    spec.moji_presets[i].size_x
                }
                "m_adMojiY" => {
                    let i = idx.first().copied().unwrap_or(0).min(9);
                    spec.moji_presets[i].size_y
                }
                "m_adMojiD" => {
                    let i = idx.first().copied().unwrap_or(0).min(9);
                    spec.moji_presets[i].spacing
                }
                "m_dPrtBairitsu" | "m_dBairitsu" | "m_dHanniBairitsu" | "m_dZoomJumpBairitsu" => 1.0,
                "m_dMojiSizeX" | "m_dMojiSizeY" => 3.0,
                _ => 0.0,
            };
            w.f64_bits(v.to_bits());
        }
    }
}

fn write_header_nodes(
    w: &mut Writer,
    spec_nodes: &[H],
    version: u32,
    spec: &JwwHeaderSpec,
    idx: &mut Vec<usize>,
) {
    for node in spec_nodes {
        match node {
            H::Rep(n, body) => {
                for i in 0..*n {
                    idx.push(i);
                    write_header_nodes(w, body, version, spec, idx);
                    idx.pop();
                }
            }
            H::When(test, then, otherwise) => {
                let branch = if test(version) { then } else { otherwise };
                write_header_nodes(w, branch, version, spec, idx);
            }
            H::F(ty, names) => {
                for name in *names {
                    write_spec_field(w, *ty, name, spec, idx);
                }
            }
        }
    }
}

/// Build a valid blank JWW document at `version` (e.g. 700) using a detailed header specification.
pub fn blank_jww_with_spec(version: u32, spec: &JwwHeaderSpec) -> Vec<u8> {
    let mut w = Writer::new(32768);
    w.bytes(b"JwwData.");
    w.u32(version);
    let mut idx = Vec::with_capacity(4);
    write_header_nodes(&mut w, HEADER, version, spec, &mut idx);
    w.count(0);
    w.count(0);
    if version >= 700 {
        w.u32(0);
    }
    w.b
}

/// Build a valid blank JWW document at `version` (e.g. 700) with group scale `scale` (e.g. 100.0 for 1:100).
pub fn blank_jww(version: u32, scale: f64) -> Vec<u8> {
    blank_jww_with_spec(version, &JwwHeaderSpec::with_scale(scale))
}
