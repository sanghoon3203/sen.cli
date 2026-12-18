//! MFC CArchive primitives (TN002), as native/codec/archive.mjs. Tags: 0 null, 0xFFFF new class, 0x8000|pid old class,
//! 0x7FFF + DWORD big pid. PIDs are shared by classes and objects and start at 1.

use sen_core::error::{fail_with, R};
use std::collections::HashMap;
use std::sync::OnceLock;
use std::borrow::Cow;

pub const NULL_TAG: u16 = 0;
pub const NEW_CLASS: u16 = 0xffff;
pub const CLASS_TAG: u16 = 0x8000;
pub const BIG_OBJECT: u16 = 0x7fff;
pub const BIG_CLASS: u32 = 0x8000_0000;

// ---- CP932 --------------------------------------------------------------------------------------------------------------

/// Decode as the WHATWG Shift_JIS decoder does (TextDecoder('shift_jis'); invalid sequences become U+FFFD).
pub fn decode_cp932(bytes: &[u8]) -> String {
    let (text, _) = encoding_rs::SHIFT_JIS.decode_without_bom_handling(bytes);
    text.into_owned()
}

fn decode_strict(bytes: &[u8]) -> Option<String> {
    encoding_rs::SHIFT_JIS.decode_without_bom_handling_and_without_replacement(bytes).map(|c| c.into_owned())
}

/// Reverse table built from the decoder, in the JS order: ED/EE (NEC-selected IBM) are visited last so U+7E8A etc. map to
/// FAxx like Windows WideCharToMultiByte; first hit otherwise wins (81CA over EEF9).
fn cp932_table() -> &'static HashMap<u32, u16> {
    static TABLE: OnceLock<HashMap<u32, u16>> = OnceLock::new();
    TABLE.get_or_init(|| {
        let mut t = HashMap::with_capacity(8000);
        for b in 0u32..0x80 { t.insert(b, b as u16); }
        for b in 0xa1u8..=0xdf {
            if let Some(s) = decode_strict(&[b]) { t.entry(s.chars().next().unwrap() as u32).or_insert(b as u16); }
        }
        let mut leads: Vec<u8> = (0x81u8..=0xfc).filter(|b| *b < 0xa0 || *b >= 0xe0).collect();
        leads.sort_by_key(|b| ((*b == 0xed || *b == 0xee) as u8, *b));
        for lead in leads {
            for trail in 0x40u8..=0xfc {
                if trail == 0x7f { continue; }
                if let Some(s) = decode_strict(&[lead, trail]) {
                    let mut it = s.chars();
                    let (c, rest) = (it.next(), it.next());
                    // a single UTF-16 unit (JS s.length === 1): one char inside the BMP
                    if let (Some(c), None) = (c, rest) {
                        if (c as u32) < 0x10000 { t.entry(c as u32).or_insert((lead as u16) << 8 | trail as u16); }
                    }
                }
            }
        }
        t
    })
}

pub fn encode_cp932(text: &str) -> Option<Vec<u8>> {
    let t = cp932_table();
    let mut out = Vec::with_capacity(text.len());
    for c in text.chars() {
        let code = *t.get(&(c as u32))?;
        if code > 0xff { out.push((code >> 8) as u8); out.push(code as u8); } else { out.push(code as u8); }
    }
    Some(out)
}

fn length_prefix(n: usize, out: &mut Vec<u8>) {
    if n < 0xff { out.push(n as u8); }
    else if n < 0xfffe { out.push(0xff); out.extend_from_slice(&(n as u16).to_le_bytes()); }
    else { out.push(0xff); out.extend_from_slice(&0xffffu16.to_le_bytes()); out.extend_from_slice(&(n as u32).to_le_bytes()); }
}

/// Canonical MFC CString bytes; CP932 when representable, else Unicode (FF FE FF prefix + UTF-16LE).
pub fn encode_cstring(text: &str, unicode: bool) -> Vec<u8> {
    let mut out = Vec::new();
    if !unicode {
        if let Some(ansi) = encode_cp932(text) { length_prefix(ansi.len(), &mut out); out.extend_from_slice(&ansi); return out; }
    }
    let wide: Vec<u16> = text.encode_utf16().collect();
    out.extend_from_slice(&[0xff, 0xfe, 0xff]);
    length_prefix(wide.len(), &mut out);
    for u in wide { out.extend_from_slice(&u.to_le_bytes()); }
    out
}

/// A CString field: its text and, while unchanged, its source bytes.
#[derive(Clone, Debug, PartialEq)]
pub struct JStr {
    pub text: String,
    pub raw: Option<Box<[u8]>>,
    pub unicode: bool,
}

impl JStr {
    pub fn new(text: impl Into<String>) -> Self { JStr { text: text.into(), raw: None, unicode: false } }
    /// The bytes encodeJww writes: the source bytes while the text is unchanged.
    pub fn bytes(&self, prefer_unicode: bool) -> std::borrow::Cow<'_, [u8]> {
        match &self.raw { Some(r) => std::borrow::Cow::Borrowed(r), None => std::borrow::Cow::Owned(encode_cstring(&self.text, prefer_unicode)) }
    }
    /// Change the text; the raw bytes go unless the text is the same.
    pub fn set(&mut self, text: &str) {
        if text != self.text { self.text = text.to_owned(); self.raw = None; }
    }
}

// ---- Reader ---------------------------------------------------------------------------------------------------------------

#[derive(Clone, Copy, Debug, PartialEq)]
pub enum TagKind { Null, New, Class, Object }

#[derive(Clone, Debug)]
pub struct Tag<'a> { pub kind: TagKind, pub pid: u32, pub name: Cow<'a, str>, pub schema: u16, pub big: bool }

#[derive(Clone, Debug)]
enum Pid<'a> { Class { name: Cow<'a, str>, schema: u16 }, Object }

pub struct Reader<'a> {
    pub b: &'a [u8],
    pub o: usize,
    pids: Vec<Option<Pid<'a>>>,
}

impl<'a> Reader<'a> {
    pub fn new(b: &'a [u8], o: usize) -> Self { Reader { b, o, pids: vec![None] } }
    #[inline]
    fn need(&mut self, n: usize) -> R<usize> {
        if self.o + n > self.b.len() { return fail_with("E_JWW_TRUNCATED", format!("offset {}+{}", self.o, n)); }
        let o = self.o;
        self.o += n;
        Ok(o)
    }
    #[inline] pub fn u8(&mut self) -> R<u8> { let o = self.need(1)?; Ok(self.b[o]) }
    #[inline] pub fn u16(&mut self) -> R<u16> { let o = self.need(2)?; Ok(u16::from_le_bytes([self.b[o], self.b[o + 1]])) }
    #[inline] pub fn u32(&mut self) -> R<u32> { let o = self.need(4)?; Ok(u32::from_le_bytes(self.b[o..o + 4].try_into().unwrap())) }
    #[inline] pub fn i32(&mut self) -> R<i32> { Ok(self.u32()? as i32) }
    #[inline] pub fn i64(&mut self) -> R<i64> { let o = self.need(8)?; Ok(i64::from_le_bytes(self.b[o..o + 8].try_into().unwrap())) }
    /// Raw bits, so NaN payloads survive (the JS keeps the source bytes of a NaN for the same reason).
    #[inline] pub fn f64_bits(&mut self) -> R<u64> { let o = self.need(8)?; Ok(u64::from_le_bytes(self.b[o..o + 8].try_into().unwrap())) }
    pub fn bytes(&mut self, n: usize) -> R<&'a [u8]> { let o = self.need(n)?; Ok(&self.b[o..o + n]) }
    /// Fast fixed-width walk, with the same failing field/offset as individual reads on truncation.
    pub fn skip_fields(&mut self, width: usize, n: usize) -> R<()> {
        if width * n <= self.b.len() - self.o { self.o += width * n; }
        else { for _ in 0..n { self.bytes(width)?; } }
        Ok(())
    }
    pub fn count(&mut self) -> R<u64> {
        let w = self.u16()?;
        if w != 0xffff { return Ok(w as u64); }
        let d = self.u32()?;
        if d != 0xffff_ffff { return Ok(d as u64); }
        Ok(self.i64()? as u64)
    }
    fn cstring_body(&mut self) -> R<(&'a [u8], bool)> {
        let mut unicode = false;
        let mut n = self.u8()? as usize;
        if n == 0xff {
            n = self.u16()? as usize;
            if n == 0xfffe {
                unicode = true;
                n = self.u8()? as usize;
                if n == 0xff { n = self.u16()? as usize; }
            }
            if n == 0xffff { n = self.u32()? as usize; }
        }
        let body = self.bytes(if unicode { n * 2 } else { n })?;
        Ok((body, unicode))
    }
    pub fn skip_cstring(&mut self) -> R<()> { self.cstring_body()?; Ok(()) }
    pub fn cstring(&mut self) -> R<JStr> {
        let start = self.o;
        let (body, unicode) = self.cstring_body()?;
        let text = if unicode {
            let units: Vec<u16> = body.as_chunks::<2>().0.iter().map(|&c| u16::from_le_bytes(c)).take_while(|&u| u != 0).collect();
            String::from_utf16_lossy(&units)
        } else {
            let clean_body = body.split(|&b| b == 0).next().unwrap_or(body);
            decode_cp932(clean_body)
        };
        Ok(JStr { text, raw: Some(self.b[start..self.o].into()), unicode })
    }
    pub fn tag(&mut self) -> R<Tag<'a>> {
        let start = self.o;
        let w = self.u16()?;
        if w == NULL_TAG { return Ok(Tag { kind: TagKind::Null, pid: 0, name: Cow::Borrowed(""), schema: 0, big: false }); }
        if w == NEW_CLASS {
            let schema = self.u16()?;
            let len = self.u16()? as usize;
            let bytes = self.bytes(len)?;
            // JWW class names are ASCII. Borrow them across class refs; keep Latin-1 errors for unknown names.
            let name = if bytes.is_ascii() { Cow::Borrowed(std::str::from_utf8(bytes).unwrap()) } else { Cow::Owned(bytes.iter().map(|&b| b as char).collect()) };
            let pid = self.pids.len() as u32;
            self.pids.push(Some(Pid::Class { name: name.clone(), schema }));
            return Ok(Tag { kind: TagKind::New, pid, name, schema, big: false });
        }
        let big = w == BIG_OBJECT;
        let v = if big { self.u32()? } else { (((w & CLASS_TAG) as u32) << 16) | (w & !CLASS_TAG) as u32 };
        let is_class = v & BIG_CLASS != 0;
        let pid = v & !BIG_CLASS;
        match self.pids.get(pid as usize) {
            Some(Some(Pid::Class { name, schema })) if is_class => Ok(Tag { kind: TagKind::Class, pid, name: name.clone(), schema: *schema, big }),
            Some(Some(Pid::Object)) if !is_class => Ok(Tag { kind: TagKind::Object, pid, name: Cow::Borrowed(""), schema: 0, big }),
            _ => fail_with("E_JWW_TAG", format!("pid {} at {}", pid, start)),
        }
    }
    pub fn register_object(&mut self) { self.pids.push(Some(Pid::Object)); }
}

// ---- Writer ---------------------------------------------------------------------------------------------------------------

pub struct Writer {
    pub b: Vec<u8>,
    classes: Vec<(&'static str, u32)>,
    next_pid: u32,
}

impl Writer {
    pub fn new(cap: usize) -> Self { Writer { b: Vec::with_capacity(cap), classes: Vec::with_capacity(8), next_pid: 1 } }
    #[inline] pub fn u8(&mut self, v: u8) { self.b.push(v); }
    #[inline] pub fn u16(&mut self, v: u16) { self.b.extend_from_slice(&v.to_le_bytes()); }
    #[inline] pub fn u32(&mut self, v: u32) { self.b.extend_from_slice(&v.to_le_bytes()); }
    #[inline] pub fn i32(&mut self, v: i32) { self.b.extend_from_slice(&v.to_le_bytes()); }
    #[inline] pub fn f64_bits(&mut self, v: u64) { self.b.extend_from_slice(&v.to_le_bytes()); }
    #[inline] pub fn bytes(&mut self, v: &[u8]) { self.b.extend_from_slice(v); }
    pub fn count(&mut self, n: u64) {
        if n < 0xffff { return self.u16(n as u16); }
        self.u16(0xffff);
        if n < 0xffff_ffff { return self.u32(n as u32); }
        self.u32(0xffff_ffff);
        self.b.extend_from_slice(&(n as i64).to_le_bytes());
    }
    fn pid_tag(&mut self, pid: u32, is_class: bool) {
        if pid < BIG_OBJECT as u32 { self.u16(if is_class { CLASS_TAG | pid as u16 } else { pid as u16 }); }
        else { self.u16(BIG_OBJECT); self.u32(if is_class { BIG_CLASS | pid } else { pid }); }
    }
    /// WriteObject for a not-yet-stored object: class tag (defining the class on first use), then the object takes a pid.
    pub fn begin_object(&mut self, name: &'static str, schema: u16) {
        if let Some(&(_, pid)) = self.classes.iter().find(|(n, _)| *n == name) { self.pid_tag(pid, true); }
        else {
            self.u16(NEW_CLASS); self.u16(schema); self.u16(name.len() as u16); self.bytes(name.as_bytes());
            self.classes.push((name, self.next_pid));
            self.next_pid += 1;
        }
        self.next_pid += 1;
    }
}

pub const fn count_length(n: usize) -> usize { if n < 0xffff { 2 } else if n < 0xffff_ffff { 6 } else { 14 } }
