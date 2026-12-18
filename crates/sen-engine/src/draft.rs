//! Ordered drafting pipeline (`patch`, `jw`, `hatch.insulation`, `hatch.lines`, `pen.recolor`) with L1/L2 & reread checks.

use crate::drafting_defaults::truthy;
use crate::patch;
use crate::{hatch, jw, line_hatch, Document};
use sen_core::error::{fail, fail_with, Fail, R};
use sen_core::fsx::{self, sha256_hex};
use sen_core::json::{Obj, Value};
use sen_core::timing::measure;

#[derive(Debug, Clone)]
pub struct DraftStep {
    pub cmd: String,
    pub params: Option<Value>,
}

pub fn default_drafting_defaults() -> Value {
    if let Ok(dir) = std::env::var("SEN_KNOWLEDGE_DIR") {
        if let Ok(text) = std::fs::read_to_string(std::path::Path::new(&dir).join("drafting-defaults.json")) {
            if let Ok(v) = sen_core::json::parse(&text) {
                return v;
            }
        }
    }
    sen_core::json::parse(include_str!("../assets/drafting-defaults.json")).unwrap_or(Value::Null)
}

pub fn command_ops(cmd: &str, doc: &Document, params: &Obj, input_name: &str) -> R<(Vec<Value>, Option<Obj>)> {
    match cmd {
        "jw" => {
            let command = match params.get("command") {
                Some(Value::Str(s)) => s.clone(),
                Some(v) if !v.is_null() => v.stringify(),
                _ => "undefined".into(),
            };
            let ids: Vec<String> = match params.get("ids") {
                None | Some(Value::Null) => vec![],
                Some(Value::Arr(a)) => a.iter().map(|x| x.as_str().map(str::to_owned).unwrap_or_default()).collect(),
                _ => vec![],
            };
            Ok((jw::command_ops(doc, &command, &ids)?, None))
        }
        "patch" => match params.get("ops") {
            Some(Value::Arr(a)) => Ok((a.clone(), None)),
            _ => fail_with("E_CLI_DATA", "ops"),
        },
        "hatch.insulation" => {
            let name = std::path::Path::new(input_name)
                .file_name()
                .map(|n| n.to_string_lossy().into_owned())
                .unwrap_or_default();
            let mut p = Obj::new()
                .with("defaults", default_drafting_defaults())
                .with("type", hatch::type_of(&name).unwrap_or("plan"));
            for (k, v) in &params.0 {
                p.set(k.clone(), v.clone());
            }
            let (ops, info) = hatch::insulation_ops(doc, &p)?;
            Ok((ops, Some(info)))
        }
        "hatch.lines" => {
            let (ops, info) = line_hatch::line_hatch_ops(doc, params)?;
            Ok((ops, Some(info)))
        }
        "expert.compose" => {
            let (ops, report) = crate::expert::compose_ops(&doc.doc, Some(input_name), &Value::Obj(params.clone()))?;
            let info = match report {
                Value::Obj(o) => Some(o),
                _ => None,
            };
            Ok((ops, info))
        }
        "pen.recolor" => {
            let integer = |k| params.get(k).and_then(Value::as_f64).filter(|n| n.is_finite() && n.fract() == 0.0);
            let (Some(from), Some(to)) = (integer("from"), integer("to")) else {
                return fail_with("E_CLI_DATA", "pen.recolor");
            };
            let layers = if truthy(params.get("layers")) {
                Some(
                    params
                        .get("layers")
                        .and_then(Value::as_arr)
                        .ok_or_else(|| Fail::with("E_CLI_DATA", "pen.recolor"))?,
                )
            } else {
                None
            };
            let ids: Vec<Value> = doc
                .entities()
                .filter(|e| {
                    e.rec.base().pen_color as f64 == from
                        && layers.is_none_or(|l| l.contains(&Value::from(e.layer())))
                })
                .map(|e| Value::from(e.id.as_str()))
                .collect();
            let info = Obj::new().with("recolored", ids.len());
            let ops = if ids.is_empty() {
                vec![]
            } else {
                vec![Obj::new()
                    .with("op", "setPen")
                    .with("ids", Value::Arr(ids))
                    .with(
                        "pen",
                        Obj::new()
                            .with("color", to)
                            .with("style", Value::Null)
                            .with("width", Value::Null),
                    )
                    .into()]
            };
            Ok((ops, Some(info)))
        }
        _ => fail_with("E_DRAFT_COMMAND", cmd),
    }
}

pub fn apply_ops_bytes(bytes: &[u8], ops: &[Value], reason: &str) -> R<(Vec<u8>, usize)> {
    if ops.is_empty() {
        return Ok((bytes.to_vec(), sen_codec::count_entities(bytes)?));
    }
    let source_hash = sha256_hex(bytes);
    let decoded = sen_codec::decode(bytes, None)?;
    let mut engine = Document::open(bytes, decoded)?;
    for chunk in ops.chunks(patch::LIMIT_OPS) {
        let p = patch::wrap(&source_hash, reason, chunk.to_vec());
        engine.stage_edit(&p, &source_hash)?;
    }
    let output = engine.bytes();
    let count = engine.size();
    match sen_codec::count_entities(&output) {
        Ok(n) if n == count => {}
        _ => return fail_with("E_JWW_EDIT_VERIFY", "codec re-read"),
    }
    Ok((output, count))
}

pub fn draft_bytes(bytes: &[u8], steps: &[DraftStep], input_name: &str) -> R<(Vec<u8>, Vec<Value>, usize)> {
    if steps.is_empty() {
        return fail("E_CLI_USAGE");
    }
    let source_hash = measure("sha256", || sha256_hex(bytes));
    let decoded = measure("decode", || sen_codec::decode(bytes, None))?;
    let mut engine = measure("engine_open", || Document::open(bytes, decoded))?;
    let mut done = Vec::new();
    for step in steps {
        let params = match &step.params {
            None => Obj::new(),
            Some(Value::Obj(o)) => o.clone(),
            Some(_) => return fail_with("E_CLI_DATA", step.cmd.as_str()),
        };
        let (ops, mut info) = measure("command_ops", || command_ops(&step.cmd, &engine, &params, input_name))?;
        if ops.is_empty() {
            return fail_with("E_PATCH_EMPTY", step.cmd.as_str());
        }
        for chunk in ops.chunks(patch::LIMIT_OPS) {
            let p = patch::wrap(&source_hash, &format!("sen draft {}", step.cmd), chunk.to_vec());
            measure("stage_edit", || engine.stage_edit(&p, &source_hash))?;
        }
        if let Some(i) = info.as_mut() {
            i.remove("bands");
        }
        let mut d = Obj::new().with("cmd", step.cmd.as_str()).with("ops", ops.len());
        if let Some(i) = info {
            d.set("info", i);
        }
        done.push(Value::Obj(d));
    }
    let output = measure("bytes", || engine.bytes());
    let count = engine.size();
    match measure("reread", || sen_codec::count_entities(&output)) {
        Ok(n) if n == count => {}
        _ => return fail_with("E_JWW_EDIT_VERIFY", "codec re-read"),
    }
    Ok((output, done, count))
}

pub fn draft_file(file: &str, steps: &[DraftStep], out: Option<&str>) -> R<Value> {
    let Some(out) = out else {
        return fail("E_CLI_USAGE");
    };
    let input = fsx::realpath(&fsx::cad_path(file)?)?;
    let target = fsx::cad_path(out)?;
    if target == input {
        return fail_with("E_OUTPUT_PATH", "never overwrite the input drawing");
    }
    let source_bytes = measure("read", || fsx::read(&fsx::path_buf(&input)))?;
    let source_hash = sha256_hex(&source_bytes);
    let norm = sen_codec::jwc::normalize_to_jww_cow(&source_bytes)?;
    let (output_jww, done, count) = draft_bytes(&norm, steps, &input)?;
    let output = sen_codec::jwc::encode_jww_for_target(&output_jww, &target)?;
    measure("write", || fsx::write_new(&fsx::path_buf(&target), &output))?;
    let output_hash = sha256_hex(&output);
    Ok(Obj::new()
        .with("schema", "sen-draft/1")
        .with("input", input)
        .with("out", target)
        .with("sourceHash", source_hash)
        .with("outputHash", output_hash)
        .with("entities", count)
        .with("steps", Value::Arr(done))
        .with("verifiedLevels", Value::Arr(vec!["L1".into(), "L2".into(), "codec-reread".into()]))
        .into())
}
