//! End-to-end tests for sen-codec, sen-understand, sen-engine (companion), and sen-plugin (loop).

use sen_codec::builder::blank_jww;
use sen_codec::jwc::{detect_format, inspect_any, CadFormat, JwcArc, JwcAttributes, JwcFile, JwcLine, JwcPoint, JwcString, JwcTemporaryPoint, JwcText};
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

/// Build a realistic 2-room 1LDK Japanese wood-frame plan directly as a native DOS `.jwc` file.
fn make_two_room_plan_jwc(float_scales: bool) -> Vec<u8> {
    let mut jwc = JwcFile::new_with_scale(100.0, float_scales);
    jwc.paper_size = 3; // A3: 420 x 297 mm, 518 units = 420 mm -> unit = 518/420
    jwc.groups[0].name = JwcString::new("1階平面");
    jwc.groups[0].layers[1].name = JwcString::new("壁");
    jwc.groups[0].layers[13].name = JwcString::new("文字");

    let unit = 518.0 / 420.0; // scale 100 -> model_mm / 100 = paper_mm
    let to_jwc = |mx: f64, my: f64| -> [f32; 2] {
        let px = mx / 100.0 + 210.0;
        let py = my / 100.0 + 148.5;
        [(px * unit) as f32, (py * unit) as f32]
    };
    let wall_attr = JwcAttributes {
        style: 1,
        color: 2,
        layer: 0x01,
        spare: 0,
        flags: 0,
    };
    let mut add_line = |a: [f64; 2], b: [f64; 2]| {
        jwc.lines.push(JwcLine {
            start: to_jwc(a[0], a[1]),
            end: to_jwc(b[0], b[1]),
            attributes: wall_attr,
        });
    };
    // Double-line outer walls (120mm) and partition wall between LDK and 洋室
    add_line([0.0, 0.0], [7280.0, 0.0]);
    add_line([7280.0, 0.0], [7280.0, 3640.0]);
    add_line([7280.0, 3640.0], [0.0, 3640.0]);
    add_line([0.0, 3640.0], [0.0, 0.0]);
    add_line([120.0, 120.0], [3580.0, 120.0]);
    add_line([3700.0, 120.0], [7160.0, 120.0]);
    add_line([7160.0, 120.0], [7160.0, 3520.0]);
    add_line([7160.0, 3520.0], [3700.0, 3520.0]);
    add_line([3580.0, 3520.0], [120.0, 3520.0]);
    add_line([120.0, 3520.0], [120.0, 120.0]);
    add_line([3580.0, 120.0], [3580.0, 3520.0]);
    add_line([3700.0, 120.0], [3700.0, 3520.0]);

    // Door swing arc at partition opening
    jwc.arcs.push(JwcArc {
        center: to_jwc(3640.0, 1500.0),
        radius: ((800.0 / 100.0) * unit) as f32,
        flatness: 10000,
        start: 0,
        end: 90 * 65536,
        tilt: 0,
        attributes: JwcAttributes {
            style: 1,
            color: 3,
            layer: 0x05,
            spare: 0,
            flags: 0,
        },
    });

    // Normal & temporary points
    jwc.points.push(JwcPoint {
        position: to_jwc(0.0, 0.0),
        layer: 0x01,
        color: 2,
        flags: 0,
    });
    jwc.temporary_points.push(JwcTemporaryPoint {
        position: to_jwc(3640.0, 1820.0),
        layer: 0x00,
    });

    // CP932 texts in DOS string pool
    let mut add_text = |p: [f64; 2], s: &str| {
        jwc.texts.push(JwcText {
            start: to_jwc(p[0], p[1]),
            end: to_jwc(p[0] + 600.0, p[1]),
            style: 3,
            layer: 0x0D,
            flags: 0,
            content: JwcString::new(s),
        });
    };
    add_text([1500.0, 1800.0], "LDK");
    add_text([5200.0, 1800.0], "洋室");
    add_text([100.0, 4200.0], "1階平面図");

    jwc.write().unwrap()
}

#[test]
fn lossless_jww_and_jwc_profiles_roundtrip() {
    let plan_bytes = make_two_room_plan_jww();
    assert_eq!(detect_format(&plan_bytes).unwrap(), CadFormat::Jww);
    let doc = decode(&plan_bytes, None).unwrap();
    assert!(doc.partial.is_none());
    let reencoded = encode(&doc, &plan_bytes).unwrap();
    assert_eq!(sha256_hex(&plan_bytes), sha256_hex(&reencoded));

    let insp = inspect_any(&plan_bytes).unwrap();
    assert_eq!(insp.get("format").and_then(Value::as_str), Some("jww"));
    assert_eq!(insp.get("lossless"), Some(&Value::Bool(true)));

    for (float_scales, expected_profile) in [(true, "fixed2421_f32"), (false, "fixed2389_u16")] {
        let jwc_bytes = make_two_room_plan_jwc(float_scales);
        assert_eq!(detect_format(&jwc_bytes).unwrap(), CadFormat::Jwc);
        let parsed = JwcFile::read(&jwc_bytes).unwrap();
        assert_eq!(parsed.profile(), expected_profile);
        let rt_bytes = parsed.write().unwrap();
        assert_eq!(
            sha256_hex(&jwc_bytes),
            sha256_hex(&rt_bytes),
            "byte-exact roundtrip failed for {expected_profile}"
        );

        let jwc_insp = inspect_any(&jwc_bytes).unwrap();
        assert_eq!(jwc_insp.get("format").and_then(Value::as_str), Some("jwc"));
        assert_eq!(jwc_insp.get("profile").and_then(Value::as_str), Some(expected_profile));
        assert_eq!(jwc_insp.get("lossless"), Some(&Value::Bool(true)));
        assert_eq!(
            jwc_insp
                .get("records")
                .and_then(|r| r.get("lines"))
                .and_then(Value::as_f64),
            Some(12.0)
        );
        let layers = jwc_insp.get("layers").and_then(Value::as_arr).unwrap();
        let wall_layer = layers
            .iter()
            .find(|l| l.get("id").and_then(Value::as_str) == Some("0:1"))
            .unwrap();
        assert_eq!(wall_layer.get("name").and_then(Value::as_str), Some("壁"));
        assert_eq!(wall_layer.get("scale").and_then(Value::as_f64), Some(100.0));
    }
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


#[test]
fn jwc_end_to_end_understand_query_companion_and_loop() {
    let dir = temp_dir("jwc_e2e");
    let src_jwc = dir.join("house.jwc");
    let jwc_bytes = make_two_room_plan_jwc(true);
    std::fs::write(&src_jwc, &jwc_bytes).unwrap();

    // 1. Understanding & Building IR directly from .jwc
    let building = ir::build_building_ir(&jwc_bytes, Some("house.jwc")).unwrap();
    assert_eq!(building.get("schema").and_then(Value::as_str), Some("sen-building-ir/1"));
    assert_eq!(building.get("format").and_then(Value::as_str), Some("jwc"));
    let rooms_n = building
        .get("summary")
        .and_then(|s| s.get("rooms"))
        .and_then(Value::as_f64)
        .unwrap_or(0.0);
    assert!(rooms_n >= 2.0, "expected >= 2 rooms from .jwc Building IR, got {rooms_n}");

    let (_, svg) = understand::render_file(&jwc_bytes, Some("house.jwc"), &Obj::new()).unwrap();
    assert!(svg.starts_with("<svg"));

    // 2. Spatial query directly on .jwc
    let q_find = query::read_local(&jwc_bytes, "find_text", &Obj::new().with("query", "거실")).unwrap();
    assert_eq!(q_find.get("ok"), Some(&Value::Bool(true)));
    let hits = q_find
        .get("result")
        .and_then(|r| r.get("total"))
        .and_then(Value::as_f64)
        .unwrap_or(0.0);
    assert!(hits >= 1.0, "Korean query '거실' should match LDK inside .jwc");

    // 3. Companion sheets from .jwc -> both .jww and .jwc
    let comp_jww = dir.join("comp_blank.jww");
    let res_blank = create_companion_file(
        src_jwc.to_str().unwrap(),
        comp_jww.to_str().unwrap(),
        CompanionMode::Blank,
        true,
        Some("JWC EXTRACT SHEET"),
        &[],
    )
    .unwrap();
    assert!(res_blank.get("entities").and_then(Value::as_f64).unwrap_or(0.0) >= 8.0);
    assert!(decode(&std::fs::read(&comp_jww).unwrap(), None).unwrap().partial.is_none());

    let comp_jwc = dir.join("comp_clone.jwc");
    create_companion_file(
        src_jwc.to_str().unwrap(),
        comp_jwc.to_str().unwrap(),
        CompanionMode::Clone,
        false,
        Some("換気計画図"),
        &[],
    )
    .unwrap();
    let cloned_parsed = JwcFile::read(&std::fs::read(&comp_jwc).unwrap()).unwrap();
    assert!(cloned_parsed.texts.iter().any(|t| t.content.text == "換気計画図"));

    // 4. Multi-pass plugin auto-drafting loop starting from .jwc
    let sim_plugin = repo_root().join("plugins/examples/sim_loop_plugin.py");
    let sim_cmd = format!(r#"python3 "{}""#, sim_plugin.display());

    let sim_out_jww = dir.join("house_sim.jww");
    let sim_res_jww = run_loop(&LoopConfig {
        input_file: src_jwc.to_str().unwrap(),
        plugin_cmd: &sim_cmd,
        out_jww: Some(sim_out_jww.to_str().unwrap()),
        companion_dir: None,
        report_path: None,
        params: Obj::new().with("outdoorTempC", -10.0).with("targetTempC", 22.0).into(),
        max_iterations: 5,
    })
    .unwrap();
    assert_eq!(sim_res_jww.get("converged"), Some(&Value::Bool(true)));
    assert_eq!(sim_res_jww.get("iterationCount").and_then(Value::as_f64), Some(2.0));
    assert!(
        sim_res_jww
            .get("results")
            .and_then(|r| r.get("verifiedSimLabels"))
            .and_then(Value::as_f64)
            .unwrap_or(0.0)
            >= 2.0
    );
    assert!(decode(&std::fs::read(&sim_out_jww).unwrap(), None).unwrap().partial.is_none());

    let sim_out_jwc = dir.join("house_sim.jwc");
    run_loop(&LoopConfig {
        input_file: src_jwc.to_str().unwrap(),
        plugin_cmd: &sim_cmd,
        out_jww: Some(sim_out_jwc.to_str().unwrap()),
        companion_dir: None,
        report_path: None,
        params: Obj::new().with("outdoorTempC", -10.0).with("targetTempC", 22.0).into(),
        max_iterations: 5,
    })
    .unwrap();
    let out_jwc_parsed = JwcFile::read(&std::fs::read(&sim_out_jwc).unwrap()).unwrap();
    assert!(
        out_jwc_parsed
            .texts
            .iter()
            .filter(|t| t.content.text.starts_with("[SIM]"))
            .count()
            >= 2,
        "output .jwc must contain auto-drafted [SIM] labels"
    );

    let _ = std::fs::remove_dir_all(&dir);
}
