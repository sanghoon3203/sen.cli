//! Pure-Rust stdio JSON-RPC 2.0 MCP server for AI agents (no Node/Studio bridge).

use crate::commands;
use sen_core::error::{fail, fail_with, Fail, R};
use sen_core::json::{self, Obj, Value};
use std::io::{BufRead, Write};

fn ty(name: &str) -> Obj {
    Obj::new().with("type", name)
}

fn strs(names: &[&str]) -> Value {
    names.iter().map(|s| Value::from(*s)).collect::<Vec<_>>().into()
}

fn schema(properties: Obj, required: &[&str]) -> Obj {
    let mut s = ty("object").with("properties", properties);
    if !required.is_empty() {
        s.set("required", strs(required));
    }
    s
}

fn tool(name: &str, description: &str, input: Obj) -> Value {
    Obj::new()
        .with("name", name)
        .with("description", description)
        .with("inputSchema", input)
        .into()
}

fn tools() -> Value {
    vec![
        tool(
            "sen_inspect",
            "Losslessly inspect a .jww or .jwc CAD file (format, SHA-256, version, layers, entity count).",
            schema(Obj::new().with("file", ty("string")), &["file"]),
        ),
        tool(
            "sen_understand",
            "Extract architectural views, layers, walls, rooms, openings, grid lines, and Building IR from a .jww or .jwc file.",
            schema(
                Obj::new()
                    .with("file", ty("string"))
                    .with("extraFiles", ty("array"))
                    .with("svgOut", ty("string"))
                    .with("irOut", ty("string"))
                    .with("data", ty("object")),
                &["file"],
            ),
        ),
        tool(
            "sen_query",
            "Run deterministic spatial queries (summary, objects, find_text, entities_in_box, entity_details, layer_summary, nearby, measure) on a .jww or .jwc file.",
            schema(
                Obj::new()
                    .with("command", ty("string").with("enum", strs(&[
                        "summary", "objects", "find_text", "entities_in_box",
                        "entity_details", "layer_summary", "nearby", "measure",
                    ])))
                    .with("file", ty("string"))
                    .with("args", ty("object")),
                &["command", "file"],
            ),
        ),
        tool(
            "sen_draft",
            "Apply ordered Patch v2 / Jw / hatch / recolor steps to a .jww or .jwc and write a brand-new L1/L2-verified .jww or .jwc copy.",
            schema(
                Obj::new()
                    .with("file", ty("string"))
                    .with("out", ty("string"))
                    .with("steps", ty("array")),
                &["file", "out", "steps"],
            ),
        ),
        tool(
            "sen_companion",
            "Create a companion drawing (.jww or .jwc) from an existing .jww/.jwc drawing in clone, blank, or overlay mode (1F/2F structural wall directness & L3 overlay).",
            schema(
                Obj::new()
                    .with("file", ty("string"))
                    .with("extraFiles", ty("array"))
                    .with("out", ty("string"))
                    .with("mode", ty("string").with("enum", strs(&["clone", "blank", "overlay"])))
                    .with("extractBase", ty("boolean"))
                    .with("title", ty("string"))
                    .with("ops", ty("array")),
                &["file", "out"],
            ),
        ),
        tool(
            "sen_loop",
            "Run an iterative Building-IR -> external plugin -> auto-drafting loop (e.g. U-value or HVAC simulation) and return computed results and output drawings.",
            schema(
                Obj::new()
                    .with("file", ty("string"))
                    .with("extraFiles", ty("array"))
                    .with("plugin", ty("string"))
                    .with("out", ty("string"))
                    .with("companionDir", ty("string"))
                    .with("report", ty("string"))
                    .with("params", ty("object"))
                    .with("maxIter", ty("integer")),
                &["file", "plugin"],
            ),
        ),
    ]
    .into()
}

fn req_str<'a>(v: &'a Value, key: &str) -> R<&'a str> {
    v.get(key)
        .and_then(Value::as_str)
        .filter(|s| !s.trim().is_empty())
        .ok_or_else(|| Fail::with("E_MCP_ARGS", format!("missing string '{key}'")))
}

fn call_tool(name: Option<&str>, input: &Value) -> R<Value> {
    match name {
        Some("sen_inspect") => commands::cmd_inspect(req_str(input, "file")?),
        Some("sen_understand") => {
            let file = req_str(input, "file")?;
            let extras: Vec<String> = input
                .get("extraFiles")
                .and_then(Value::as_arr)
                .map(|a| a.iter().filter_map(Value::as_str).map(str::to_owned).collect())
                .unwrap_or_default();
            let svg = input.get("svgOut").and_then(Value::as_str);
            let ir = input.get("irOut").and_then(Value::as_str);
            let data = input
                .get("data")
                .and_then(Value::as_obj)
                .cloned()
                .unwrap_or_default();
            commands::cmd_understand(file, &extras, svg, ir, &data)
        }
        Some("sen_query") => {
            let cmd = req_str(input, "command")?;
            let file = req_str(input, "file")?;
            let args = input
                .get("args")
                .and_then(Value::as_obj)
                .cloned()
                .unwrap_or_default();
            commands::cmd_query(cmd, file, &args)
        }
        Some("sen_draft") => {
            let file = req_str(input, "file")?;
            let out = req_str(input, "out")?;
            let arr = input
                .get("steps")
                .and_then(Value::as_arr)
                .ok_or_else(|| Fail::with("E_MCP_ARGS", "missing array 'steps'"))?;
            let mut steps = Vec::new();
            for s in arr {
                let cmd = s
                    .get("cmd")
                    .and_then(Value::as_str)
                    .ok_or_else(|| Fail::with("E_MCP_ARGS", "step missing 'cmd'"))?;
                steps.push(sen_engine::draft::DraftStep {
                    cmd: cmd.to_owned(),
                    params: s.get("params").cloned(),
                });
            }
            sen_engine::draft::draft_file(file, &steps, Some(out))
        }
        Some("sen_companion") => {
            let file = req_str(input, "file")?;
            let extras: Vec<String> = input
                .get("extraFiles")
                .and_then(Value::as_arr)
                .map(|a| a.iter().filter_map(Value::as_str).map(str::to_owned).collect())
                .unwrap_or_default();
            let out = req_str(input, "out")?;
            let mode_s = input.get("mode").and_then(Value::as_str).unwrap_or("blank");
            let mode = sen_engine::companion::CompanionMode::parse(mode_s)?;
            let extract_base = matches!(input.get("extractBase"), Some(Value::Bool(true)));
            let title = input.get("title").and_then(Value::as_str);
            let ops = match input.get("ops") {
                Some(Value::Arr(a)) => a.as_slice(),
                _ => &[],
            };
            sen_engine::companion::create_companion_file_with_extras(
                file, out, &extras, mode, extract_base, title, ops,
            )
        }
        Some("sen_loop") => {
            let file = req_str(input, "file")?;
            let extras: Vec<String> = input
                .get("extraFiles")
                .and_then(Value::as_arr)
                .map(|a| a.iter().filter_map(Value::as_str).map(str::to_owned).collect())
                .unwrap_or_default();
            let plugin = req_str(input, "plugin")?;
            let out = input.get("out").and_then(Value::as_str);
            let cdir = input.get("companionDir").and_then(Value::as_str);
            let report = input.get("report").and_then(Value::as_str);
            let params = input.get("params").cloned().unwrap_or_else(|| Obj::new().into());
            let max_iter = input
                .get("maxIter")
                .and_then(Value::as_f64)
                .map(|n| n.max(1.0) as usize)
                .unwrap_or(5);
            sen_plugin::run_loop(&sen_plugin::LoopConfig {
                input_file: file,
                extra_files: &extras,
                plugin_cmd: plugin,
                out_jww: out,
                companion_dir: cdir,
                report_path: report,
                params,
                max_iterations: max_iter,
            })
        }
        _ => fail_with("E_MCP_TOOL", name.unwrap_or("")),
    }
}

fn handle(req: &Value) -> Option<Value> {
    let id = req.get("id").cloned();
    let method = req.get("method").and_then(Value::as_str).unwrap_or("");
    let params = req.get("params");
    let ok = |result: Value| {
        id.clone().map(|id| {
            Obj::new()
                .with("jsonrpc", "2.0")
                .with("id", id)
                .with("result", result)
                .into()
        })
    };
    let err = |code: i64, message: &str| {
        id.clone().map(|id| {
            Obj::new()
                .with("jsonrpc", "2.0")
                .with("id", id)
                .with("error", Obj::new().with("code", code).with("message", message))
                .into()
        })
    };

    match method {
        "initialize" => ok(Obj::new()
            .with("protocolVersion", "2024-11-05")
            .with("capabilities", Obj::new().with("tools", Obj::new()))
            .with("serverInfo", Obj::new().with("name", "sen").with("version", env!("CARGO_PKG_VERSION")))
            .into()),
        "notifications/initialized" => None,
        "tools/list" => ok(Obj::new().with("tools", tools()).into()),
        "tools/call" => {
            let name = params.and_then(|p| p.get("name")).and_then(Value::as_str);
            let args = params
                .and_then(|p| p.get("arguments"))
                .cloned()
                .unwrap_or_else(|| Obj::new().into());
            let (text, is_error) = match call_tool(name, &args) {
                Ok(v) => (v.stringify(), false),
                Err(e) => (commands::error_json(&e).stringify(), true),
            };
            let mut r = Obj::new().with(
                "content",
                Value::Arr(vec![Obj::new().with("type", "text").with("text", text).into()]),
            );
            if is_error {
                r.set("isError", true);
            }
            ok(r.into())
        }
        _ => {
            if id.is_some() {
                err(-32601, "Method not found")
            } else {
                let _ = fail::<()>("E_MCP_METHOD");
                None
            }
        }
    }
}

pub fn serve() -> ! {
    let stdin = std::io::stdin();
    let mut stdout = std::io::stdout().lock();
    for line in stdin.lock().lines() {
        let Ok(line) = line else { break };
        if line.trim().is_empty() {
            continue;
        }
        let resp = match json::parse(&line) {
            Ok(req) => handle(&req),
            Err(_) => Some(
                Obj::new()
                    .with("jsonrpc", "2.0")
                    .with("id", Value::Null)
                    .with("error", Obj::new().with("code", -32700).with("message", "Parse error"))
                    .into(),
            ),
        };
        if let Some(r) = resp {
            let _ = writeln!(stdout, "{}", r.stringify());
            let _ = stdout.flush();
        }
    }
    std::process::exit(0)
}
