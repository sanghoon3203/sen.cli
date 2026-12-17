//! End-to-end tests for sen-codec, sen-understand, sen-engine (companion), and sen-plugin (loop).

use sen_codec::builder::blank_jww;
use sen_codec::jwc::{detect_format, inspect_any, CadFormat, JwcDocument};
use sen_codec::{decode, encode};
use sen_core::fsx::sha256_hex;
use sen_core::json::{Obj, Value};
use sen_engine::companion::{create_companion_file, CompanionMode};
use sen_engine::draft::apply_ops_bytes;
use sen_plugin::{run_loop, LoopConfig};
use sen_understand::{ir, query, understand};
use std::path::{Path, PathBuf};
use std::time::{SystemTime, UNIX_EPOCH};

fn temp_dir(tag: &str) -> PathBuf {
    let nanos = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap()
        .as_nanos();
    let p = std::env::temp_dir().join(format!("sen_cli_{tag}_{}_{}", std::process::id(), nanos));
    std::fs::create_dir_all(&p).unwrap();
    p
}

fn line_op(layer: &str, a: [f64; 2], b: [f64; 2]) -> Value {
    Obj::new()
        .with("op", "add")
        .with("tempId", Value::Null)
        .with(
            "entity",
            Obj::new()
                .with("kind", "line")
                .with("layer", layer)
                .with("start", Value::Arr(vec![a[0].into(), a[1].into()]))
                .with("end", Value::Arr(vec![b[0].into(), b[1].into()]))
                .with(
                    "pen",
                    Obj::new()
                        .with("color", 2)
                        .with("style", 1)
                        .with("width", Value::Null),
                ),
        )
        .into()
}

fn text_op(layer: &str, at: [f64; 2], text: &str) -> Value {
    Obj::new()
        .with("op", "add")
        .with("tempId", Value::Null)
        .with(
            "entity",
            Obj::new()
                .with("kind", "text")
                .with("layer", layer)
                .with("at", Value::Arr(vec![at[0].into(), at[1].into()]))
                .with("text", text)
                .with("height", 3.0)
                .with("width", 3.0)
                .with("spacing", 0)
                .with("angle", 0)
                .with("style", Value::Null)
                .with("color", 2),
        )
        .into()
}

/// Construct a realistic double-line 2-room Japanese wood-frame plan (LDK + 洋室, 120mm walls, 1:100).
fn make_two_room_plan_jww() -> Vec<u8> {
    let blank = blank_jww(700, 100.0);
    let mut ops = Vec::new();
    // Outer rectangle outer face: (0,0) - (7280, 3640)
    ops.push(line_op("0:1", [0.0, 0.0], [7280.0, 0.0]));
    ops.push(line_op("0:1", [7280.0, 0.0], [7280.0, 3640.0]));
    ops.push(line_op("0:1", [7280.0, 3640.0], [0.0, 3640.0]));
    ops.push(line_op("0:1", [0.0, 3640.0], [0.0, 0.0]));
    // Outer rectangle inner face: 120mm inside
    ops.push(line_op("0:1", [120.0, 120.0], [3580.0, 120.0]));
    ops.push(line_op("0:1", [3700.0, 120.0], [7160.0, 120.0]));
    ops.push(line_op("0:1", [7160.0, 120.0], [7160.0, 3520.0]));
    ops.push(line_op("0:1", [7160.0, 3520.0], [3700.0, 3520.0]));
    ops.push(line_op("0:1", [3580.0, 3520.0], [120.0, 3520.0]));
    ops.push(line_op("0:1", [120.0, 3520.0], [120.0, 120.0]));
    // Partition wall between x=3580 and x=3700
    ops.push(line_op("0:1", [3580.0, 120.0], [3580.0, 3520.0]));
    ops.push(line_op("0:1", [3700.0, 120.0], [3700.0, 3520.0]));
    // Room labels & sheet title
    ops.push(text_op("0:D", [1500.0, 1800.0], "LDK"));
    ops.push(text_op("0:D", [5200.0, 1800.0], "洋室"));
    ops.push(text_op("0:D", [100.0, 4200.0], "1階平面図"));

    let (bytes, count) = apply_ops_bytes(&blank, &ops, "build synthetic 2-room plan").unwrap();
    assert_eq!(count, ops.len());
    bytes
}

fn repo_root() -> PathBuf {
    Path::new(env!("CARGO_MANIFEST_DIR"))
        .parent()
        .unwrap()
        .parent()
        .unwrap()
        .to_path_buf()
}

#[test]
fn lossless_jww_roundtrip_and_jwc_container() {
    let plan_bytes = make_two_room_plan_jww();
    assert_eq!(detect_format(&plan_bytes).unwrap(), CadFormat::Jww);
    let doc = decode(&plan_bytes, None).unwrap();
    assert!(doc.partial.is_none());
    let reencoded = encode(&doc, &plan_bytes).unwrap();
    assert_eq!(sha256_hex(&plan_bytes), sha256_hex(&reencoded));

    let insp = inspect_any(&plan_bytes).unwrap();
    assert_eq!(insp.get("format").and_then(Value::as_str), Some("jww"));
    assert_eq!(insp.get("lossless"), Some(&Value::Bool(true)));

    // Synthetic JWC_DATA container
    let mut jwc_bytes = b"JWC_DATA".to_vec();
    jwc_bytes.extend_from_slice(&[0x01, 0x00, 0xAA, 0xBB, 0xCC, 0xDD]);
    assert_eq!(detect_format(&jwc_bytes).unwrap(), CadFormat::Jwc);
    let jwc_doc = JwcDocument::decode(&jwc_bytes).unwrap();
    assert_eq!(jwc_doc.to_bytes(), jwc_bytes.as_slice());
    let jwc_insp = inspect_any(&jwc_bytes).unwrap();
    assert_eq!(jwc_insp.get("format").and_then(Value::as_str), Some("jwc"));
    assert_eq!(jwc_insp.get("lossless"), Some(&Value::Bool(true)));
}

#[test]
fn understand_query_and_building_ir() {
    let plan_bytes = make_two_room_plan_jww();
    let hash = sha256_hex(&plan_bytes);
    let doc = decode(&plan_bytes, None).unwrap();

    let outline = understand::outline(&plan_bytes, Some("plan.jww"), &Obj::new()).unwrap();
    assert_eq!(outline.get("schema").and_then(Value::as_str), Some("sen-understand/1"));
    let views = outline.get("views").and_then(Value::as_arr).unwrap();
    assert!(!views.is_empty());

    let (_, svg) = understand::render_file(&plan_bytes, Some("plan.jww"), &Obj::new()).unwrap();
    assert!(svg.starts_with("<svg"));

    let building = ir::build_building_ir(&plan_bytes, Some("plan.jww")).unwrap();
    assert_eq!(building.get("schema").and_then(Value::as_str), Some("sen-building-ir/1"));
    let rooms_n = building
        .get("summary")
        .and_then(|s| s.get("rooms"))
        .and_then(Value::as_f64)
        .unwrap_or(0.0);
    assert!(rooms_n >= 2.0, "expected >= 2 rooms in Building IR, got {rooms_n}");

    let q_sum = query::read_local(&plan_bytes, "summary", &Obj::new()).unwrap();
    assert_eq!(q_sum.get("schema").and_then(Value::as_str), Some("sen-summary/1"));

    let q_find = query::read_local(
        &plan_bytes,
        "find_text",
        &Obj::new().with("query", "거실"),
    )
    .unwrap();
    assert_eq!(q_find.get("ok"), Some(&Value::Bool(true)));
    let total_hits = q_find
        .get("result")
        .and_then(|r| r.get("total"))
        .and_then(Value::as_f64)
        .unwrap_or(0.0);
    assert!(total_hits >= 1.0, "Korean query '거실' should match LDK");
    assert_eq!(sha256_hex(&encode(&doc, &plan_bytes).unwrap()), hash);
}

#[test]
fn companion_clone_and_blank_extract() {
    let dir = temp_dir("companion");
    let src = dir.join("plan.jww");
    std::fs::write(&src, make_two_room_plan_jww()).unwrap();

    let clone_out = dir.join("plan_clone.jww");
    let res_clone = create_companion_file(
        src.to_str().unwrap(),
        clone_out.to_str().unwrap(),
        CompanionMode::Clone,
        false,
        Some("換気プロット図"),
        &[text_op("0:2", [500.0, -500.0], "CLONE NOTE")],
    )
    .unwrap();
    assert_eq!(res_clone.get("mode").and_then(Value::as_str), Some("clone"));
    assert!(clone_out.exists());

    let blank_out = dir.join("plan_blank.jww");
    let res_blank = create_companion_file(
        src.to_str().unwrap(),
        blank_out.to_str().unwrap(),
        CompanionMode::Blank,
        true,
        Some("BLOCK SHEET"),
        &[],
    )
    .unwrap();
    assert_eq!(res_blank.get("mode").and_then(Value::as_str), Some("blank"));
    let ents = res_blank
        .get("entities")
        .and_then(Value::as_f64)
        .unwrap_or(0.0);
    assert!(ents >= 8.0, "blank --extract-base should draft extracted room geometry");
    let blank_bytes = std::fs::read(&blank_out).unwrap();
    assert!(decode(&blank_bytes, None).unwrap().partial.is_none());

    let _ = std::fs::remove_dir_all(&dir);
}

#[test]
fn plugin_loop_uvalue_and_sim_two_pass() {
    let dir = temp_dir("loop");
    let src = dir.join("house.jww");
    std::fs::write(&src, make_two_room_plan_jww()).unwrap();

    // 1. U-value plugin (single pass)
    let u_plugin = repo_root().join("plugins/examples/uvalue_plugin.py");
    let u_out = dir.join("house_u.jww");
    let u_rep = dir.join("u_report.json");
    let u_cmd = format!(r#"python3 "{}""#, u_plugin.display());
    let u_res = run_loop(&LoopConfig {
        input_file: src.to_str().unwrap(),
        plugin_cmd: &u_cmd,
        out_jww: Some(u_out.to_str().unwrap()),
        companion_dir: None,
        report_path: Some(u_rep.to_str().unwrap()),
        params: Obj::new().with("u_wall", 0.25).into(),
        max_iterations: 3,
    })
    .unwrap();
    assert_eq!(u_res.get("converged"), Some(&Value::Bool(true)));
    assert_eq!(u_res.get("iterationCount").and_then(Value::as_f64), Some(1.0));
    let ua = u_res
        .get("results")
        .and_then(|r| r.get("uaValueWM2K"))
        .and_then(Value::as_f64)
        .unwrap_or(0.0);
    assert!(ua > 0.0);
    assert!(u_out.exists() && u_rep.exists());

    // 2. 2-pass simulation auto-drafting loop + companion emission
    let sim_plugin = repo_root().join("plugins/examples/sim_loop_plugin.py");
    let sim_out = dir.join("house_sim.jww");
    let cdir = dir.join("companions");
    let sim_rep = dir.join("sim_report.json");
    let sim_cmd = format!(r#"python3 "{}""#, sim_plugin.display());
    let sim_res = run_loop(&LoopConfig {
        input_file: src.to_str().unwrap(),
        plugin_cmd: &sim_cmd,
        out_jww: Some(sim_out.to_str().unwrap()),
        companion_dir: Some(cdir.to_str().unwrap()),
        report_path: Some(sim_rep.to_str().unwrap()),
        params: Obj::new().with("outdoorTempC", -10.0).with("targetTempC", 22.0).into(),
        max_iterations: 5,
    })
    .unwrap();
    assert_eq!(sim_res.get("converged"), Some(&Value::Bool(true)));
    assert_eq!(sim_res.get("iterationCount").and_then(Value::as_f64), Some(2.0));
    let verified = sim_res
        .get("results")
        .and_then(|r| r.get("verifiedSimLabels"))
        .and_then(Value::as_f64)
        .unwrap_or(0.0);
    assert!(verified >= 2.0, "pass 2 must see [SIM] labels drafted in pass 1");
    assert!(cdir.join("sim_overlay.jww").exists());
    assert!(sim_out.exists() && sim_rep.exists());

    let _ = std::fs::remove_dir_all(&dir);
}
