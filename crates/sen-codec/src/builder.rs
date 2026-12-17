//! Programmatic creation of clean, Jw_cad-compatible .jww documents from the declarative HEADER schema.

use crate::archive::Writer;
use crate::header::{H, HEADER, T};

fn write_default_field(w: &mut Writer, ty: T, name: &str, scale: f64) {
    match ty {
        T::Str => {
            w.u8(0);
        }
        T::U32 => {
            let v: u32 = match name {
                "m_nZumen" => 3,
                "m_anGLay" => 1,
                "m_aanLay" => 1,
                "m_nMojiColor" => 2,
                "m_nDrawGamenTen" | "m_nDrawPrtTen" | "m_nColorPrint" => 1,
                _ => 0,
            };
            w.u32(v);
        }
        T::F64 => {
            let v: f64 = match name {
                "m_adScale" => scale,
                "m_dPrtBairitsu" | "m_dBairitsu" | "m_dHanniBairitsu" | "m_dZoomJumpBairitsu" => 1.0,
                "m_dMojiSizeX" | "m_dMojiSizeY" => 3.0,
                _ => 0.0,
            };
            w.f64_bits(v.to_bits());
        }
    }
}

fn write_header_nodes(w: &mut Writer, spec: &[H], version: u32, scale: f64) {
    for node in spec {
        match node {
            H::Rep(n, body) => {
                for _ in 0..*n {
                    write_header_nodes(w, body, version, scale);
                }
            }
            H::When(test, then, otherwise) => {
                let branch = if test(version) { then } else { otherwise };
                write_header_nodes(w, branch, version, scale);
            }
            H::F(ty, names) => {
                for name in *names {
                    write_default_field(w, *ty, name, scale);
                }
            }
        }
    }
}

/// Build a valid blank JWW document at `version` (e.g. 700) with group scale `scale` (e.g. 100.0 for 1:100).
pub fn blank_jww(version: u32, scale: f64) -> Vec<u8> {
    let scale = if scale.is_finite() && scale > 0.0 { scale } else { 100.0 };
    let mut w = Writer::new(32768);
    w.bytes(b"JwwData.");
    w.u32(version);
    write_header_nodes(&mut w, HEADER, version, scale);
    w.count(0);
    w.count(0);
    if version >= 700 {
        w.u32(0);
    }
    w.b
}
