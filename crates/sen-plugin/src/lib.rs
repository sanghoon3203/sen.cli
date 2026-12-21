//! External application plugin protocol (`sen-plugin-request/1` -> `sen-plugin-response/1`)
//! driving simulation-based auto-drafting loops, companion sheet generation, and analytical results.

use sen_core::error::{fail_with, R};
use sen_core::fsx::{self, sha256_hex};
use sen_core::json::{self, Obj, Value};
use sen_engine::companion::{create_companion_bytes, CompanionMode};
use sen_engine::draft::apply_ops_bytes;
use sen_understand::ir::{build_building_ir_with_extras, extract_cad_backdrop};
use std::io::Write;
use std::path::Path;
use std::process::{Command, Stdio};

pub struct LoopConfig<'a> {
    pub input_file: &'a str,
    pub extra_files: &'a [String],
    pub plugin_cmd: &'a str,
    pub out_jww: Option<&'a str>,
    pub companion_dir: Option<&'a str>,
    pub report_path: Option<&'a str>,
    pub params: Value,
    pub max_iterations: usize,
}

fn invoke_plugin(cmd_str: &str, request: &Value) -> R<Value> {
    let mut cmd = if cfg!(windows) {
        let mut c = Command::new("cmd");
        c.arg("/C").arg(cmd_str);
        c
    } else {
        let mut c = Command::new("sh");
        c.arg("-c").arg(cmd_str);
        c
    };

    let mut child = cmd
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .map_err(|e| sen_core::error::Fail::with("E_PLUGIN_SPAWN", format!("{cmd_str}: {e}")))?;

    if let Some(mut stdin) = child.stdin.take() {
        let payload = request.stringify();
        stdin
            .write_all(payload.as_bytes())
            .map_err(|e| sen_core::error::Fail::with("E_PLUGIN_IO", e.to_string()))?;
    }

    let output = child
        .wait_with_output()
        .map_err(|e| sen_core::error::Fail::with("E_PLUGIN_WAIT", e.to_string()))?;

    if !output.status.success() {
        let stderr = String::from_utf8_lossy(&output.stderr).trim().to_string();
        return fail_with(
            "E_PLUGIN_EXIT",
            format!("exit {:?}: {}", output.status.code(), stderr),
        );
    }

    let stdout = String::from_utf8(output.stdout)
        .map_err(|e| sen_core::error::Fail::with("E_PLUGIN_STDOUT", e.to_string()))?;
    let val = json::parse(stdout.trim())
        .map_err(|e| sen_core::error::Fail::with("E_PLUGIN_JSON", format!("invalid JSON from plugin: {e:?}")))?;
    Ok(val)
}

pub fn run_loop(cfg: &LoopConfig<'_>) -> R<Value> {
    if cfg.max_iterations == 0 {
        return fail_with("E_CLI_USAGE", "max-iter must be >= 1");
    }
    let input = fsx::realpath(&fsx::cad_path(cfg.input_file)?)?;
    if let Some(out) = cfg.out_jww {
        let target = fsx::cad_path(out)?;
        if target == input {
            return fail_with("E_OUTPUT_PATH", "never overwrite the input drawing");
        }
    }

    let source_bytes = fsx::read(&fsx::path_buf(&input))?;
    let source_hash = sha256_hex(&source_bytes);
    let mut working_bytes = sen_codec::jwc::normalize_to_jww_cow(&source_bytes)?.into_owned();
    let file_name = Path::new(&input)
        .file_name()
        .and_then(|n| n.to_str())
        .map(str::to_owned);

    let mut loaded_extras: Vec<(String, Vec<u8>)> = Vec::with_capacity(cfg.extra_files.len());
    for ef in cfg.extra_files {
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

    let want_pdf = ["pdfOut", "proofPdfOut", "plotPdfOut"].iter().any(|k| {
        cfg.params
            .get(k)
            .and_then(Value::as_str)
            .is_some_and(|s| !s.trim().is_empty())
    });
    let extra_backdrops: Vec<Value> = if want_pdf {
        let mut bs = Vec::with_capacity(loaded_extras.len());
        for (ename, ebytes) in &loaded_extras {
            if let Ok(bd) = extract_cad_backdrop(ebytes, Some(ename.as_str())) {
                bs.push(bd);
            }
        }
        bs
    } else {
        Vec::new()
    };

    let mut iterations_log = Vec::new();
    let mut final_results = Value::Null;
    let mut final_diagnostics = Value::Arr(vec![]);
    let mut final_companions_spec: Vec<Value> = Vec::new();
    let mut converged = false;

    for iter in 1..=cfg.max_iterations {
        let working_hash = sha256_hex(&working_bytes);
        let mut building_ir = build_building_ir_with_extras(&working_bytes, file_name.as_deref(), &extra_refs)?;
        if want_pdf {
            let mut all_bd = Vec::with_capacity(1 + extra_backdrops.len());
            if let Ok(bd) = extract_cad_backdrop(&working_bytes, file_name.as_deref()) {
                all_bd.push(bd);
            }
            all_bd.extend(extra_backdrops.iter().cloned());
            if let Value::Obj(o) = &mut building_ir {
                o.set("cadBackdrops", Value::Arr(all_bd));
            }
        }
        let req: Value = Obj::new()
            .with("schema", "sen-plugin-request/1")
            .with("iteration", iter)
            .with("maxIterations", cfg.max_iterations)
            .with("sourceFile", input.as_str())
            .with("workingHash", working_hash.as_str())
            .with("building", building_ir)
            .with("params", cfg.params.clone())
            .into();

        let resp = invoke_plugin(cfg.plugin_cmd, &req)?;
        let iter_converged = resp
            .get("converged")
            .and_then(|v| match v {
                Value::Bool(b) => Some(*b),
                _ => None,
            })
            .unwrap_or(true);

        if let Some(res) = resp.get("results") {
            final_results = res.clone();
        }
        if let Some(diag) = resp.get("diagnostics") {
            final_diagnostics = diag.clone();
        }
        if let Some(Value::Arr(cs)) = resp.get("companionSheets") {
            final_companions_spec = cs.clone();
        }

        let mut compose_audit = Value::Null;
        let ops_applied: usize;
        if let Some(compose_req @ Value::Obj(_)) = resp.get("composeRequest") {
            let (next_bytes, creport) =
                sen_engine::expert::compose_bytes(&working_bytes, file_name.as_deref(), compose_req)?;
            working_bytes = next_bytes;
            ops_applied = creport.get("opsCount").and_then(Value::as_f64).unwrap_or(0.0) as usize;
            if let Some(aud) = creport.get("audit") {
                compose_audit = aud.clone();
            }
        } else {
            let ops_vec = match resp.get("draftOps") {
                None | Some(Value::Null) => Vec::new(),
                Some(Value::Arr(a)) => a.clone(),
                Some(_) => return fail_with("E_PLUGIN_SCHEMA", "draftOps must be an array"),
            };

            ops_applied = ops_vec.len();
            if !ops_vec.is_empty() {
                let (next_bytes, _) = apply_ops_bytes(&working_bytes, &ops_vec, &format!("sen loop iter {iter}"))?;
                working_bytes = next_bytes;
            }
        }
        let entities = sen_codec::count_entities(&working_bytes)?;
        let post_hash = sha256_hex(&working_bytes);

        let mut iter_obj = Obj::new()
            .with("iteration", iter)
            .with("opsApplied", ops_applied)
            .with("entities", entities)
            .with("workingHash", post_hash)
            .with("converged", iter_converged);
        if !compose_audit.is_null() {
            iter_obj.set("composeAudit", compose_audit);
        }
        iterations_log.push(iter_obj.into());

        converged = iter_converged;
        if converged {
            break;
        }
    }

    let mut out_written = Value::Null;
    let mut final_output_hash = sha256_hex(&working_bytes);
    if let Some(out) = cfg.out_jww {
        let target = fsx::cad_path(out)?;
        let out_bytes = sen_codec::jwc::encode_jww_for_target(&working_bytes, &target)?;
        final_output_hash = sha256_hex(&out_bytes);
        fsx::write_new(&fsx::path_buf(&target), &out_bytes)?;
        out_written = Value::from(target);
    }

    let mut companions_written = Vec::new();
    if let Some(cdir) = cfg.companion_dir {
        if !final_companions_spec.is_empty() {
            let dir_path = Path::new(cdir);
            std::fs::create_dir_all(dir_path).map_err(fsx::io_fail)?;
            for (idx, item) in final_companions_spec.iter().enumerate() {
                let raw_name = item
                    .get("name")
                    .and_then(Value::as_str)
                    .map(str::to_owned)
                    .unwrap_or_else(|| format!("companion_{}.jww", idx + 1));
                let safe_name = Path::new(&raw_name)
                    .file_name()
                    .and_then(|n| n.to_str())
                    .ok_or_else(|| sen_core::error::Fail::with("E_PLUGIN_SCHEMA", "invalid companion name"))?;
                let mut fname = safe_name.to_owned();
                let lower = fname.to_ascii_lowercase();
                if !lower.ends_with(".jww") && !lower.ends_with(".jwc") {
                    fname.push_str(".jww");
                }
                let mode_str = item.get("mode").and_then(Value::as_str).unwrap_or("blank");
                let mode = CompanionMode::parse(mode_str)?;
                let extract_base = matches!(item.get("extractBase"), Some(Value::Bool(true)));
                let title = item.get("title").and_then(Value::as_str);
                let extra_ops = match item.get("ops") {
                    Some(Value::Arr(a)) => a.as_slice(),
                    _ => &[],
                };
                let comp = create_companion_bytes(
                    &working_bytes,
                    file_name.as_deref(),
                    mode,
                    extract_base,
                    title,
                    extra_ops,
                )?;
                let comp_bytes = sen_codec::jwc::encode_jww_for_target(&comp.bytes, &fname)?;
                let comp_hash = sha256_hex(&comp_bytes);
                let target_path = dir_path.join(&fname);
                fsx::write_new(&target_path, &comp_bytes)?;
                companions_written.push(
                    Obj::new()
                        .with("name", fname)
                        .with("path", target_path.to_string_lossy().into_owned())
                        .with("mode", mode.as_str())
                        .with("extractBase", extract_base)
                        .with("entities", comp.entities)
                        .with("outputHash", comp_hash)
                        .into(),
                );
            }
        }
    }

    let summary_obj = Obj::new()
        .with("schema", "sen-loop/1")
        .with("input", input)
        .with("sourceHash", source_hash)
        .with("outputHash", final_output_hash)
        .with("plugin", cfg.plugin_cmd)
        .with("converged", converged)
        .with("iterationCount", iterations_log.len())
        .with("iterations", Value::Arr(iterations_log))
        .with("out", out_written)
        .with("companions", Value::Arr(companions_written))
        .with("diagnostics", final_diagnostics)
        .with("results", final_results);
    let summary_val: Value = summary_obj.into();

    if let Some(rp) = cfg.report_path {
        let mut pretty = summary_val.stringify();
        pretty.push('\n');
        fsx::write_new(&fsx::path_buf(&fsx::resolve(rp)), pretty.as_bytes())?;
    }

    Ok(summary_val)
}
