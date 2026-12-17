pub mod archive;
pub mod builder;
pub mod header;
pub mod jwc;
pub mod record;
pub mod view;

use sen_core::error::{fail, fail_with, Fail, R};
use sen_core::json::{Obj, Value};
use archive::{count_length, JStr, Reader, TagKind, Writer};
use header::Header;
use record::{Cls, Ctx, Rec, WCtx};

const SIGNATURE: &[u8] = b"JwwData.";

#[derive(Clone, Debug, PartialEq)]
pub enum Diagnostic {
    NanField { field: String, offset: usize },
    BigPidTag { offset: usize },
    TrailingBytes { offset: usize, length: usize },
    PartialDecode { offset: usize, error: String },
}

impl Diagnostic {
    pub fn to_json(&self) -> Value {
        match self {
            Diagnostic::NanField { field, offset } => Obj::new().with("code", "NAN_FIELD").with("field", field.as_str()).with("offset", *offset).into(),
            Diagnostic::BigPidTag { offset } => Obj::new().with("code", "BIG_PID_TAG").with("offset", *offset).into(),
            Diagnostic::TrailingBytes { offset, length } => Obj::new().with("code", "TRAILING_BYTES").with("offset", *offset).with("length", *length).into(),
            Diagnostic::PartialDecode { offset, error } => Obj::new().with("code", "PARTIAL_DECODE").with("offset", *offset).with("error", error.as_str()).into(),
        }
    }
}

#[derive(Clone, Copy, Debug, PartialEq)]
pub struct Span { pub start: usize, pub end: usize, pub tag: TagKind }

#[derive(Clone, Debug, PartialEq)]
pub struct Entity {
    pub id: String,
    pub rec: Rec,
    /// [tag offset, end offset, tag kind] in the decoded source; None on created or changed entities.
    pub span: Option<Span>,
    /// Child records of a block definition (CDataList).
    pub children: Option<Vec<Entity>>,
}

impl Entity {
    pub fn cls(&self) -> Cls { self.rec.cls() }
    /// "G:L" in upper-case hex.
    pub fn layer(&self) -> String { let b = self.rec.base(); format!("{:X}:{:X}", b.glayer, b.layer) }
}

#[derive(Clone, Debug, PartialEq)]
pub struct Partial { pub offset: usize, pub code: String, pub message: String }

#[derive(Clone, Debug)]
pub struct Image { pub name: JStr, pub data: Vec<u8> }

#[derive(Clone, Debug, Default)]
pub struct Spans { pub header: (usize, usize), pub entities: Option<(usize, usize)>, pub blocks: Option<(usize, usize)>, pub images: Option<(usize, usize)> }

#[derive(Clone, Debug)]
pub struct Doc {
    pub version: u32,
    pub header: Header,
    pub entities: Vec<Entity>,
    pub blocks: Vec<Entity>,
    pub images: Option<Vec<Image>>,
    pub trailer: Vec<u8>,
    /// First-seen class schema per class, in first-seen order (JS object key order).
    pub schemas: Vec<(Cls, u16)>,
    pub diagnostics: Vec<Diagnostic>,
    pub spans: Spans,
    pub source_length: usize,
    pub partial: Option<Partial>,
    pub passthrough: Option<Vec<u8>>,
    pub unicode_strings: bool,
}

impl Doc {
    /// Schema number encodeJww writes in the class tag of `cls`.
    pub fn class_schema(&self, cls: Cls) -> u16 {
        self.schemas.iter().find(|(c, _)| *c == cls).map(|x| x.1).unwrap_or_else(|| self.default_schema())
    }
    pub fn default_schema(&self) -> u16 { self.schemas.first().map(|x| x.1).unwrap_or(self.version.min(0xffff) as u16) }
    pub fn wctx(&self) -> WCtx { WCtx { version: self.version, prefer_unicode: self.unicode_strings } }
}

struct Decoder<'a> { r: Reader<'a>, version: u32, diags: Vec<Diagnostic>, schemas: Vec<(Cls, u16)> }

// Shared tag validation: the structural walk must reject the same null/object refs and unknown classes.
fn read_class<'a>(r: &mut Reader<'a>) -> R<(Cls, archive::Tag<'a>)> {
    let at = r.o;
    let tag = r.tag()?;
    if matches!(tag.kind, TagKind::Null | TagKind::Object) {
        return fail_with("E_JWW_UNSUPPORTED_TAG", format!("{} at {}", if tag.kind == TagKind::Null { "null" } else { "object" }, at));
    }
    let cls = match Cls::of(&tag.name) { Some(c) => c, None => return record::unknown_class(&tag.name, at) };
    r.register_object();
    Ok((cls, tag))
}

impl Decoder<'_> {
    fn object(&mut self, id: String) -> R<Entity> {
        let at = self.r.o;
        let (cls, tag) = read_class(&mut self.r)?;
        if tag.big { self.diags.push(Diagnostic::BigPidTag { offset: at }); }
        if !self.schemas.iter().any(|(c, _)| *c == cls) { self.schemas.push((cls, tag.schema)); }
        let rec = record::read_rec(cls, &mut self.r, &mut Ctx { version: self.version, diags: &mut self.diags })?;
        let children = if cls == Cls::List { Some(self.list(&format!("{}/e", id))?) } else { None };
        Ok(Entity { id, rec, span: Some(Span { start: at, end: self.r.o, tag: tag.kind }), children })
    }
    fn list(&mut self, prefix: &str) -> R<Vec<Entity>> {
        let n = self.r.count()?;
        let mut items = Vec::with_capacity((n as usize).min(1 << 20));
        for i in 0..n { items.push(self.object(format!("{}{}", prefix, i))?); }
        Ok(items)
    }
}

/// Decode JWW bytes into an editable document that re-encodes byte-exactly. Ids are positional (`e<i>`, `b<i>`) unless
/// `ids` (one per entity) is given.
pub fn decode(bytes: &[u8], ids: Option<&[String]>) -> R<Doc> {
    if bytes.len() < 12 || &bytes[..8] != SIGNATURE { return fail("E_JWW_FORMAT"); }
    let mut d = Decoder { r: Reader::new(bytes, 8), version: 0, diags: Vec::new(), schemas: Vec::new() };
    let version = d.r.u32()?;
    d.version = version;
    let header = header::read_header(&mut d.r, version, &mut d.diags).map_err(|e| Fail::with("E_JWW_HEADER", e.message()))?;
    let mut doc = Doc { version, header, entities: Vec::new(), blocks: Vec::new(), images: None, trailer: Vec::new(), schemas: Vec::new(),
        diagnostics: Vec::new(), spans: Spans { header: (8, d.r.o), ..Default::default() }, source_length: bytes.len(), partial: None, passthrough: None, unicode_strings: false };
    let body = (|| -> R<()> {
        let at = d.r.o;
        doc.entities = d.list("e")?; doc.spans.entities = Some((at, d.r.o));
        let at = d.r.o;
        doc.blocks = d.list("b")?; doc.spans.blocks = Some((at, d.r.o));
        let at = d.r.o;
        if version >= 700 && d.r.o < bytes.len() {
            let n = d.r.u32()?;
            let mut images = Vec::new();
            for _ in 0..n {
                let name = d.r.cstring()?;
                let size = d.r.u32()? as usize;
                images.push(Image { name, data: d.r.bytes(size)?.to_vec() });
            }
            doc.images = Some(images);
            doc.spans.images = Some((at, d.r.o));
        }
        doc.trailer = bytes[d.r.o..].to_vec();
        if !doc.trailer.is_empty() { d.diags.push(Diagnostic::TrailingBytes { offset: d.r.o, length: doc.trailer.len() }); }
        Ok(())
    })();
    if let Err(e) = body {
        // Keep the original bytes so the document still round-trips; structural edits are refused.
        doc.partial = Some(Partial { offset: d.r.o, code: e.code.clone(), message: e.message() });
        doc.passthrough = Some(bytes.to_vec());
        d.diags.push(Diagnostic::PartialDecode { offset: d.r.o, error: e.message() });
    }
    doc.diagnostics = d.diags;
    doc.schemas = d.schemas;
    if let (Some(ids), None) = (ids, &doc.partial) {
        if ids.len() != doc.entities.len() { return fail_with("E_JWW_IDS_MISMATCH", format!("{} ids for {} entities", ids.len(), doc.entities.len())); }
        for (e, id) in doc.entities.iter_mut().zip(ids) { e.id = id.clone(); }
    }
    // New strings follow the drawing's text convention (newer Jw_cad writes Unicode CStrings); CP932 otherwise.
    let (mut uni, mut ansi) = (0usize, 0usize);
    for e in &doc.entities { if let Rec::Moji(m) = &e.rec { if m.text.unicode { uni += 1 } else { ansi += 1 } } }
    doc.unicode_strings = uni > ansi;
    Ok(doc)
}

/// Body bytes of one record exactly as encode writes them (no class tag; a block definition without its child list).
pub fn encode_record(doc: &Doc, rec: &Rec) -> R<Vec<u8>> {
    let mut w = Writer::new(128);
    record::write_rec(&mut w, rec, &doc.wctx())?;
    Ok(w.b)
}

/// Props of a record body of class `cls` written by encode_record; trailing bytes are an error.
pub fn decode_record(doc: &Doc, cls: Cls, body: &[u8]) -> R<Rec> {
    let mut r = Reader::new(body, 0);
    let mut diags = Vec::new();
    let rec = record::read_rec(cls, &mut r, &mut Ctx { version: doc.version, diags: &mut diags })?;
    if r.o != body.len() { return fail_with("E_JWW_RECORD_LENGTH", format!("{}: {} trailing bytes", cls.name(), body.len() - r.o)); }
    Ok(rec)
}

fn write_list(w: &mut Writer, items: &[Entity], doc: &Doc, c: &WCtx) -> R<()> {
    w.count(items.len() as u64);
    for e in items {
        w.begin_object(e.cls().name(), doc.class_schema(e.cls()));
        record::write_rec(w, &e.rec, c)?;
        if let Some(ch) = &e.children { write_list(w, ch, doc, c)?; }
    }
    Ok(())
}

/// Encode a document from `decode` back to JWW bytes. The header is the source header (it is never edited), so `source`
/// must be the decoded bytes; everything after it is serialized from the records.
pub fn encode(doc: &Doc, source: &[u8]) -> R<Vec<u8>> {
    if let Some(p) = &doc.passthrough { return Ok(p.clone()); }
    let c = doc.wctx();
    let mut w = Writer::new(doc.source_length + 4096);
    w.bytes(&source[..doc.spans.header.1]);
    write_list(&mut w, &doc.entities, doc, &c)?;
    write_list(&mut w, &doc.blocks, doc, &c)?;
    if let Some(images) = &doc.images {
        w.u32(images.len() as u32);
        for im in images { w.bytes(&im.name.bytes(c.prefer_unicode)); w.u32(im.data.len() as u32); w.bytes(&im.data); }
    }
    w.bytes(&doc.trailer);
    Ok(w.b)
}

/// Length of the MFC tag at `at` in `src` (2, 6 for a big pid, 6 + name for a new class).
pub fn tag_length(src: &[u8], at: usize) -> usize {
    let w = u16::from_le_bytes([src[at], src[at + 1]]);
    if w == archive::NEW_CLASS { 6 + u16::from_le_bytes([src[at + 4], src[at + 5]]) as usize } else if w == archive::BIG_OBJECT { 6 } else { 2 }
}

/// Structure check of JWW bytes without building records: signature, header, every class tag and record length, block
/// lists, images. Returns the entity count, or the error decode would hit. (The JS re-decodes the whole file for this.)
pub fn count_entities(bytes: &[u8]) -> R<usize> {
    let (mut r, version) = read_start(bytes)?;
    header::skip_header(&mut r, version).map_err(|e| Fail::with("E_JWW_HEADER", e.message()))?;
    let mut n = 0;
    walk_body(&mut r, version, &mut n).map_err(|e| Fail::with(&e.code, e.message()))?;
    Ok(n)
}

fn read_start(bytes: &[u8]) -> R<(Reader<'_>, u32)> {
    if bytes.len() < 12 || &bytes[..8] != SIGNATURE { return fail("E_JWW_FORMAT"); }
    let mut r = Reader::new(bytes, 8);
    let version = r.u32()?;
    Ok((r, version))
}

fn walk_list(r: &mut Reader, version: u32) -> R<usize> {
    let n = r.count()?;
    for _ in 0..n {
        let (cls, _) = read_class(r)?;
        record::skip_rec(cls, r, version)?;
        if cls == Cls::List { walk_list(r, version)?; }
    }
    Ok(n as usize)
}

fn walk_body(r: &mut Reader, version: u32, n: &mut usize) -> R<()> {
    // Assign only after the entire entity list succeeds, like Decoder::list.
    *n = walk_list(r, version)?;
    walk_list(r, version)?;
    if version >= 700 && r.o < r.b.len() {
        let images = r.u32()?;
        for _ in 0..images { r.skip_cstring()?; let size = r.u32()? as usize; r.bytes(size)?; }
    }
    // decode accepts arbitrary trailer bytes and an absent image section at EOF.
    Ok(())
}

/// inspect needs the header/count/partial status, not entity IDs, geometry, images or raw string copies.
pub fn inspect(bytes: &[u8]) -> R<(Header, usize, Option<Partial>)> {
    let (mut r, version) = read_start(bytes)?;
    let header = header::read_header(&mut r, version, &mut Vec::new()).map_err(|e| Fail::with("E_JWW_HEADER", e.message()))?;
    let mut n = 0;
    let partial = walk_body(&mut r, version, &mut n).err().map(|e| Partial { offset: r.o, code: e.code.clone(), message: e.message() });
    Ok((header, n, partial))
}

pub const fn count_len(n: usize) -> usize { count_length(n) }
