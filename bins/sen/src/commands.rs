//! CLI command parser and dispatcher for `sen`.

use sen_codec::jwc;
use sen_core::error::{fail, fail_with, Fail, R};
use sen_core::fsx;
use sen_core::json::{self, Obj, Value};
use sen_engine::companion::{create_companion_file_with_extras, CompanionMode};
use sen_engine::draft::{draft_file, DraftStep};
use sen_plugin::{run_loop, LoopConfig};
use sen_understand::{diff, ir, query, understand};
use std::collections::HashMap;
use std::path::Path;

const FLAGS: &[&str] = &["--help", "--version", "--extract-base", "--json", "--overlay"];
const VALUES: &[&str] = &[
    "--out",
    "--svg",
    "--ir",
    "--data",
    "--cmd",
    "--params",
    "--mode",
    "--title",
    "--ops",
    "--plugin",
    "--companion-dir",
    "--report",
    "--max-iter",
    "--extra",
    "--prompt",
    "--builder",
];

#[derive(Debug, Default)]
struct ParsedArgs {
    command: Option<String>,
    pos: Vec<String>,
    extras: Vec<String>,
    flags: HashMap<String, String>,
    steps: Vec<DraftStep>,
}

impl ParsedArgs {
    fn flag(&self, k: &str) -> bool {
        self.flags.contains_key(k)
    }
    fn value(&self, k: &str) -> Option<&str> {
        self.flags.get(k).map(String::as_str)
    }
}

pub fn error_json(e: &Fail) -> Value {
    let mut err = Obj::new().with("code", e.code.as_str());
    if let Some(d) = &e.detail {
        err.set("detail", d.as_str());
    }
    Obj::new().with("schema", "sen-error/1").with("error", err).into()
}

fn parse_json_or_file(raw: &str) -> R<Value> {
    let text = match raw.strip_prefix('@') {
        Some(f) => fsx::read_text(&fsx::path_buf(f)).map_err(|_| Fail::new("E_CLI_DATA"))?,
        None => raw.to_owned(),
    };
    json::parse(&text).map_err(|_| Fail::new("E_CLI_DATA"))
}

fn parse_data_obj(raw: Option<&str>) -> R<Obj> {
    let Some(r) = raw else {
        return Ok(Obj::new());
    };
    match parse_json_or_file(r)? {
        Value::Obj(o) => Ok(o),
        _ => Err(Fail::new("E_CLI_DATA")),
    }
}

fn parse_args(argv: &[String]) -> R<ParsedArgs> {
    let mut a = ParsedArgs {
        command: argv.first().cloned(),
        ..Default::default()
    };
    let args = if argv.is_empty() { argv } else { &argv[1..] };
    let is_draft = a.command.as_deref() == Some("draft");
    let mut i = 0;
    while i < args.len() {
        let v = &args[i];
        if is_draft && (v == "--cmd" || v == "--params") {
            i += 1;
            let n = args.get(i).ok_or_else(|| Fail::new("E_CLI_USAGE"))?;
            if v == "--cmd" {
                if n.starts_with("--") {
                    return fail("E_CLI_USAGE");
                }
                a.steps.push(DraftStep {
                    cmd: n.clone(),
                    params: None,
                });
            } else {
                match a.steps.last_mut() {
                    Some(s) if s.params.is_none() => s.params = Some(parse_json_or_file(n)?),
                    _ => return fail("E_CLI_USAGE"),
                }
            }
        } else if v.starts_with("--") {
            if FLAGS.contains(&v.as_str()) {
                a.flags.insert(v.clone(), String::new());
            } else if VALUES.contains(&v.as_str()) {
                let n = args.get(i + 1).ok_or_else(|| Fail::new("E_CLI_USAGE"))?;
                if n.is_empty() || n.starts_with("--") {
                    return fail("E_CLI_USAGE");
                }
                if v == "--extra" {
                    a.extras.push(n.clone());
                } else {
                    a.flags.insert(v.clone(), n.clone());
                }
                i += 1;
            } else {
                return fail_with("E_CLI_USAGE", format!("unknown flag {v}"));
            }
        } else {
            a.pos.push(v.clone());
        }
        i += 1;
    }
    Ok(a)
}

fn help_json() -> Value {
    Obj::new()
        .with("schema", "sen-help/1")
        .with("name", "sen")
        .with("version", env!("CARGO_PKG_VERSION"))
        .with(
            "commands",
            Value::Arr(vec![
                "inspect <file.jww|file.jwc>".into(),
                "understand <file.jww|file.jwc> [--extra <file.jww|file.jwc>]... [--svg <out.svg>] [--ir <out.json>] [--data <json|@file>]".into(),
                "query <summary|objects|find_text|entities_in_box|entity_details|layer_summary|nearby|measure> <file.jww|file.jwc> [--data <json|@file>]".into(),
                "draft <file.jww|file.jwc> --out <new.jww|new.jwc> --cmd <patch|jw|hatch.insulation|hatch.lines|pen.recolor> [--params <json|@file>]".into(),
                "companion <file.jww|file.jwc> --out <new.jww|new.jwc> [--extra <file.jww|file.jwc>]... [--mode <clone|blank|overlay>] [--extract-base] [--title <text>] [--ops <json|@file>]".into(),
                "loop <file.jww|file.jwc> --plugin <cmd> [--extra <file.jww|file.jwc>]... [--out <new.jww|new.jwc>] [--companion-dir <dir>] [--report <report.json>] [--params <json|@file>] [--max-iter <N>]".into(),
                "compose <file.jww|file.jwc> --out <new.jww|new.jwc> [--prompt <text>] [--builder <name>] [--data <json|@file>] [--svg <out.svg>]".into(),
                "diff <before.jww|jwc> <after.jww|jwc> | diff --overlay <file.jww|jwc>".into(),
                "mcp".into(),
                "version".into(),
            ]),
        )
        .into()
}

pub fn cmd_inspect(file: &str) -> R<Value> {
    let resolved = fsx::realpath(&fsx::cad_path(file)?)?;
    let bytes = fsx::read(&fsx::path_buf(&resolved))?;
    let mut out = jwc::inspect_any(&bytes)?;
    if let Value::Obj(o) = &mut out {
        o.set("file", resolved);
    }
    Ok(out)
}

pub fn cmd_understand(file: &str, extras: &[String], svg_out: Option<&str>, ir_out: Option<&str>, data: &Obj) -> R<Value> {
    let resolved = fsx::realpath(&fsx::cad_path(file)?)?;
    let bytes = fsx::read(&fsx::path_buf(&resolved))?;
    let name = Path::new(&resolved).file_name().and_then(|n| n.to_str());

    let mut loaded_extras: Vec<(String, Vec<u8>)> = Vec::with_capacity(extras.len());
    for ef in extras {
        let ep = fsx::realpath(&fsx::cad_path(ef)?)?;
        let ebytes = fsx::read(&fsx::path_buf(&ep))?;
        let ename = Path::new(&ep)
            .file_name()
            .and_then(|n| n.to_str())
            .unwrap_or("extra.jww")
            .to_owned();
        loaded_extras.push((ename, ebytes));
    }
    let extra_refs: Vec<(&[u8], Option<&str>)> = loaded_extras
        .iter()
        .map(|(n, b)| (b.as_slice(), Some(n.as_str())))
        .collect();

    let mut res = understand::outline(&bytes, name, data)?;
    if !extra_refs.is_empty() {
        let building = ir::build_building_ir_with_extras(&bytes, name, &extra_refs)?;
        if let (Value::Obj(o), Some(asm)) = (&mut res, building.get("assembly")) {
            o.set("assembly", asm.clone());
        }
    }

    if let Some(svg_path) = svg_out {
        if !svg_path.to_ascii_lowercase().ends_with(".svg") {
            return fail_with("E_CLI_OUT", "--svg must write a .svg file");
        }
        let (_, svg) = understand::render_file(&bytes, name, data)?;
        fsx::write_new(&fsx::path_buf(&fsx::resolve(svg_path)), svg.as_bytes())?;
        if let Value::Obj(o) = &mut res {
            o.set("svgOut", svg_path);
        }
    }

    if let Some(ir_path) = ir_out {
        let building = ir::build_building_ir_with_extras(&bytes, name, &extra_refs)?;
        let mut txt = building.stringify();
        txt.push('\n');
        fsx::write_new(&fsx::path_buf(&fsx::resolve(ir_path)), txt.as_bytes())?;
        if let Value::Obj(o) = &mut res {
            o.set("irOut", ir_path);
        }
    }

    Ok(res)
}

pub fn cmd_diff(before_file: &str, after_file: Option<&str>) -> R<Value> {
    let rb = fsx::realpath(&fsx::cad_path(before_file)?)?;
    let bb = fsx::read(&fsx::path_buf(&rb))?;
    let bn = Path::new(&rb).file_name().and_then(|n| n.to_str());
    match after_file {
        Some(af) => {
            let ra = fsx::realpath(&fsx::cad_path(af)?)?;
            let ba = fsx::read(&fsx::path_buf(&ra))?;
            let an = Path::new(&ra).file_name().and_then(|n| n.to_str());
            diff::diff_pair(&bb, &ba, bn, an)
        }
        None => diff::audit_overlay(&bb, bn),
    }
}

pub fn cmd_query(subcmd: &str, file: &str, args: &Obj) -> R<Value> {
    let resolved = fsx::realpath(&fsx::cad_path(file)?)?;
    let bytes = fsx::read(&fsx::path_buf(&resolved))?;
    query::read_local(&bytes, subcmd, args)
}

pub fn cmd_compose(
    file: &str,
    out: &str,
    prompt: Option<&str>,
    builder: Option<&str>,
    data: &Obj,
    svg_out: Option<&str>,
) -> R<Value> {
    let mut req = data.clone();
    if let Some(p) = prompt {
        req.set("prompt", p);
    }
    if let Some(b) = builder {
        req.set("builder", b);
    }
    sen_engine::expert::compose_file(file, out, &req.into(), svg_out)
}

pub fn main_argv(argv: &[String]) -> R<Value> {
    if argv.first().map(String::as_str) == Some("mcp") {
        crate::mcp::serve();
    }
    let a = parse_args(argv)?;
    match a.command.as_deref() {
        None | Some("help") | Some("--help") => Ok(help_json()),
        Some(_) if a.flag("--help") => Ok(help_json()),
        Some(_) if a.flag("--version") => Ok(Obj::new()
            .with("schema", "sen-version/1")
            .with("name", "sen")
            .with("version", env!("CARGO_PKG_VERSION"))
            .into()),
        Some("version") | Some("--version") => Ok(Obj::new()
            .with("schema", "sen-version/1")
            .with("name", "sen")
            .with("version", env!("CARGO_PKG_VERSION"))
            .into()),
        Some("inspect") => {
            if a.pos.len() != 1 {
                return fail("E_CLI_USAGE");
            }
            cmd_inspect(&a.pos[0])
        }
        Some("understand") => {
            if a.pos.len() != 1 {
                return fail("E_CLI_USAGE");
            }
            let data = parse_data_obj(a.value("--data"))?;
            cmd_understand(&a.pos[0], &a.extras, a.value("--svg"), a.value("--ir"), &data)
        }
        Some("diff") => {
            if a.flag("--overlay") || a.pos.len() == 1 {
                if a.pos.len() != 1 {
                    return fail("E_CLI_USAGE");
                }
                cmd_diff(&a.pos[0], None)
            } else if a.pos.len() == 2 {
                cmd_diff(&a.pos[0], Some(&a.pos[1]))
            } else {
                fail("E_CLI_USAGE")
            }
        }
        Some("query") => {
            if a.pos.len() != 2 {
                return fail("E_CLI_USAGE");
            }
            let data = parse_data_obj(a.value("--data"))?;
            cmd_query(&a.pos[0], &a.pos[1], &data)
        }
        Some("draft") => {
            if a.pos.len() != 1 {
                return fail("E_CLI_USAGE");
            }
            draft_file(&a.pos[0], &a.steps, a.value("--out"))
        }
        Some("compose") => {
            if a.pos.len() != 1 {
                return fail("E_CLI_USAGE");
            }
            let Some(out) = a.value("--out") else {
                return fail("E_CLI_USAGE");
            };
            let data = parse_data_obj(a.value("--data"))?;
            cmd_compose(
                &a.pos[0],
                out,
                a.value("--prompt"),
                a.value("--builder"),
                &data,
                a.value("--svg"),
            )
        }
        Some("companion") => {
            if a.pos.len() != 1 {
                return fail("E_CLI_USAGE");
            }
            let Some(out) = a.value("--out") else {
                return fail("E_CLI_USAGE");
            };
            let mode = CompanionMode::parse(a.value("--mode").unwrap_or("blank"))?;
            let ops = match a.value("--ops") {
                None => Vec::new(),
                Some(raw) => match parse_json_or_file(raw)? {
                    Value::Arr(arr) => arr,
                    _ => return fail_with("E_CLI_DATA", "--ops must be a JSON array"),
                },
            };
            create_companion_file_with_extras(
                &a.pos[0],
                out,
                &a.extras,
                mode,
                a.flag("--extract-base"),
                a.value("--title"),
                &ops,
            )
        }
        Some("loop") => {
            if a.pos.len() != 1 {
                return fail("E_CLI_USAGE");
            }
            let Some(plugin) = a.value("--plugin") else {
                return fail("E_CLI_USAGE");
            };
            let params = match a.value("--params") {
                None => Obj::new().into(),
                Some(raw) => parse_json_or_file(raw)?,
            };
            let max_iter = match a.value("--max-iter") {
                None => 5,
                Some(s) => s
                    .parse::<usize>()
                    .map_err(|_| Fail::with("E_CLI_USAGE", "--max-iter must be an integer"))?,
            };
            run_loop(&LoopConfig {
                input_file: &a.pos[0],
                extra_files: &a.extras,
                plugin_cmd: plugin,
                out_jww: a.value("--out"),
                companion_dir: a.value("--companion-dir"),
                report_path: a.value("--report"),
                params,
                max_iterations: max_iter,
            })
        }
        Some(other) => fail_with("E_CLI_USAGE", format!("unknown command {other}")),
    }
}
