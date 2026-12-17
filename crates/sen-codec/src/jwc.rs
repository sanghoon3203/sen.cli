//! Lossless .jwc container support and unified JWW/JWC format router.

use crate::header::Header;
use crate::{inspect, view};
use sen_core::error::{fail_with, R};
use sen_core::fsx::sha256_hex;
use sen_core::json::{Obj, Value};

const JWW_SIG: &[u8] = b"JwwData.";
const JWC_SIG: &[u8] = b"JWC_DATA";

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
    } else if bytes.starts_with(JWC_SIG) {
        Ok(CadFormat::Jwc)
    } else {
        fail_with("E_CAD_FORMAT", "unsupported CAD signature (expected JwwData. or JWC_DATA)")
    }
}

/// Lossless JWC document container preserving the exact raw bytes for round-trip fidelity.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct JwcDocument {
    pub raw: Vec<u8>,
    pub sha256: String,
    pub version_word: u16,
}

impl JwcDocument {
    pub fn decode(bytes: &[u8]) -> R<Self> {
        if !bytes.starts_with(JWC_SIG) || bytes.len() < 12 {
            return fail_with("E_JWC_FORMAT", "invalid JWC_DATA header");
        }
        let version_word = u16::from_le_bytes([bytes[8], bytes[9]]);
        Ok(Self {
            raw: bytes.to_vec(),
            sha256: sha256_hex(bytes),
            version_word,
        })
    }

    pub fn to_bytes(&self) -> &[u8] {
        &self.raw
    }
}

pub fn inspect_jwc(bytes: &[u8]) -> R<Value> {
    let doc = JwcDocument::decode(bytes)?;
    Ok(Obj::new()
        .with("schema", "sen-inspect/1")
        .with("format", "jwc")
        .with("lossless", true)
        .with("sourceHash", doc.sha256)
        .with("bytes", doc.raw.len())
        .with("versionWord", doc.version_word as u64)
        .with("note", "JWC_DATA lossless container verified; binary payload preserved byte-for-byte")
        .into())
}

pub fn inspect_jww(bytes: &[u8]) -> R<Value> {
    let (header, entities, partial): (Header, usize, Option<crate::Partial>) = inspect(bytes)?;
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
