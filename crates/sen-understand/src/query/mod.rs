//! Local drawing reads (drawing-read.mjs): no consent, masking, redaction or host calls.
mod geometry;
mod context;
mod recognize;

use sen_codec as codec;
use sen_core::error::{fail_with, R};
use sen_core::json::{Obj, Value};

pub fn read_local(bytes: &[u8], command: &str, args: &Obj) -> R<Value> {
    let hash = sen_core::fsx::sha256_hex(bytes);
    let norm = codec::jwc::normalize_to_jww_cow(bytes)?;
    let doc = codec::decode(&norm, None)?;
    if let Some(p) = &doc.partial { return fail_with("E_JWW_CODEC_PARTIAL", &p.message); }
    // openDrawingReader builds the index before dispatch, including for objects.
    let index = geometry::Index::new(bytes, &doc, hash.clone())?;
    if command == "summary" {
        return Ok(Obj::new().with("schema", "sen-summary/1").with("sourceHash", hash).with("summary", context::summary(&index)).into());
    }
    if command == "objects" {
        let mut objects = recognize::objects(&doc);
        if let Some(kinds) = args.get("kinds").and_then(Value::as_arr).filter(|v| !v.is_empty()) {
            objects.retain(|o| kinds.iter().any(|k| Some(k) == o.get("kind")));
        }
        return Ok(Obj::new().with("schema", "sen-objects/1").with("sourceHash", hash).with("source", "jww")
            .with("count", objects.len()).with("objects", objects).into());
    }
    if !["find_text", "entities_in_box", "entity_details", "layer_summary", "nearby", "measure"].contains(&command) {
        return fail_with("E_CLI_USAGE", "read commands: summary, objects, find_text, entities_in_box, entity_details, layer_summary, nearby, measure");
    }
    let (ok, result) = match context::run(&index, command, args) {
        Ok(v) => (true, v), Err(e) => (false, Obj::new().with("error", e.code).with("detail", e.detail).into()),
    };
    Ok(Obj::new().with("schema", "sen-query/1").with("sourceHash", hash).with("tool", command).with("ok", ok).with("result", result).into())
}
