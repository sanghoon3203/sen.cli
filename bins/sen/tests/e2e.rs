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
    let ops = vec![
        // Outer rectangle outer face: (0,0) - (7280, 3640)
        line_op("0:1", [0.0, 0.0], [7280.0, 0.0]),
        line_op("0:1", [7280.0, 0.0], [7280.0, 3640.0]),
        line_op("0:1", [7280.0, 3640.0], [0.0, 3640.0]),
        line_op("0:1", [0.0, 3640.0], [0.0, 0.0]),
        // Outer rectangle inner face: 120mm inside
        line_op("0:1", [120.0, 120.0], [3580.0, 120.0]),
        line_op("0:1", [3700.0, 120.0], [7160.0, 120.0]),
        line_op("0:1", [7160.0, 120.0], [7160.0, 3520.0]),
        line_op("0:1", [7160.0, 3520.0], [3700.0, 3520.0]),
        line_op("0:1", [3580.0, 3520.0], [120.0, 3520.0]),
        line_op("0:1", [120.0, 3520.0], [120.0, 120.0]),
        // Partition wall between x=3580 and x=3700
        line_op("0:1", [3580.0, 120.0], [3580.0, 3520.0]),
        line_op("0:1", [3700.0, 120.0], [3700.0, 3520.0]),
        // Room labels & sheet title
        text_op("0:D", [1500.0, 1800.0], "LDK"),
        text_op("0:D", [5200.0, 1800.0], "洋室"),
        text_op("0:D", [100.0, 4200.0], "1階平面図"),
    ];

    let (bytes, count) = apply_ops_bytes(&blank, &ops, "build synthetic 2-room plan").unwrap();
    assert_eq!(count, ops.len());
    bytes
}

fn python_exe() -> &'static str {
    if cfg!(windows) { "python" } else { "python3" }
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
    let u_cmd = format!(r#"{} "{}""#, python_exe(), u_plugin.display());
    let u_res = run_loop(&LoopConfig {
        input_file: src.to_str().unwrap(),
        extra_files: &[],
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
    let sim_cmd = format!(r#"{} "{}""#, python_exe(), sim_plugin.display());
    let sim_res = run_loop(&LoopConfig {
        input_file: src.to_str().unwrap(),
        extra_files: &[],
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
    let sim_cmd = format!(r#"{} "{}""#, python_exe(), sim_plugin.display());

    let sim_out_jww = dir.join("house_sim.jww");
    let sim_res_jww = run_loop(&LoopConfig {
        input_file: src_jwc.to_str().unwrap(),
        extra_files: &[],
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
        extra_files: &[],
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

fn arc_circle_op(layer: &str, center: [f64; 2], radius: f64, color: i64) -> Value {
    Obj::new()
        .with("op", "add")
        .with("tempId", Value::Null)
        .with(
            "entity",
            Obj::new()
                .with("kind", "arc")
                .with("layer", layer)
                .with("center", Value::Arr(vec![center[0].into(), center[1].into()]))
                .with("radius", radius)
                .with("startAngle", 0.0)
                .with("sweepAngle", 360.0)
                .with("flatness", Value::Null)
                .with("tilt", Value::Null)
                .with(
                    "pen",
                    Obj::new()
                        .with("color", color)
                        .with("style", 1)
                        .with("width", Value::Null),
                ),
        )
        .into()
}

fn push_double_wall(ops: &mut Vec<Value>, layer: &str, a: [f64; 2], b: [f64; 2], half_t: f64) {
    let dx = b[0] - a[0];
    let dy = b[1] - a[1];
    let len = dx.hypot(dy);
    if len < 1e-6 {
        return;
    }
    let nx = -dy / len * half_t;
    let ny = dx / len * half_t;
    ops.push(line_op(layer, [a[0] + nx, a[1] + ny], [b[0] + nx, b[1] + ny]));
    ops.push(line_op(layer, [a[0] - nx, a[1] - ny], [b[0] - nx, b[1] - ny]));
}

/// Add a 1F + 2F 910mm-module plan pair (1F=7280x3640, 2F=5460x3640 with 下屋 + 吹抜 + 階段 + non-aligned 2F wall)
/// and optional section view at `sec_y`.
fn build_multistory_ops(shift_2f: Option<[f64; 2]>, sec_y: Option<f64>) -> (Vec<Value>, Vec<Value>) {
    let mut ops_1f = vec![
        // 1F (x: 0..7280, y: 0..3640) centered on 910mm 壁芯 (thickness 120mm => half_t = 60mm)
        // Outer boundary closed loops at +-60
        line_op("0:1", [-60.0, -60.0], [7340.0, -60.0]),
        line_op("0:1", [7340.0, -60.0], [7340.0, 3700.0]),
        line_op("0:1", [7340.0, 3700.0], [-60.0, 3700.0]),
        line_op("0:1", [-60.0, 3700.0], [-60.0, -60.0]),
        // Inner faces at 60..3580 (LDK) and 3700..7220 (玄関 + 階段)
        line_op("0:1", [60.0, 60.0], [3580.0, 60.0]),
        line_op("0:1", [3580.0, 60.0], [3580.0, 3580.0]),
        line_op("0:1", [3580.0, 3580.0], [60.0, 3580.0]),
        line_op("0:1", [60.0, 3580.0], [60.0, 60.0]),
        line_op("0:1", [3700.0, 60.0], [7220.0, 60.0]),
        line_op("0:1", [7220.0, 60.0], [7220.0, 1760.0]),
        line_op("0:1", [7220.0, 1760.0], [3700.0, 1760.0]),
        line_op("0:1", [3700.0, 1760.0], [3700.0, 60.0]),
        line_op("0:1", [3700.0, 1880.0], [7220.0, 1880.0]),
        line_op("0:1", [7220.0, 1880.0], [7220.0, 3580.0]),
        line_op("0:1", [7220.0, 3580.0], [3700.0, 3580.0]),
        line_op("0:1", [3700.0, 3580.0], [3700.0, 1880.0]),
    ];

    // 1F Stair treads inside 3700..5460, 1880..3580 (7 treads at pitch 220mm)
    for k in 0..7 {
        let sx = 3900.0 + k as f64 * 220.0;
        ops_1f.push(line_op("0:1", [sx, 2100.0], [sx, 3100.0]));
    }
    // 1F labels + 通り芯 bubbles X1, X2, X3, Y1, Y2
    ops_1f.push(text_op("0:D", [1500.0, 1800.0], "LDK"));
    ops_1f.push(text_op("0:D", [5200.0, 900.0], "玄関"));
    ops_1f.push(text_op("0:D", [5600.0, 2700.0], "階段"));
    ops_1f.push(text_op("0:D", [200.0, 4200.0], "1階平面図"));
    ops_1f.push(text_op("0:D", [200.0, -500.0], "CH=2,400"));
    for (lbl, x) in [("X1", 0.0), ("X2", 3640.0), ("X3", 7280.0)] {
        ops_1f.push(line_op("0:0", [x, -1100.0], [x, 4200.0]));
        ops_1f.push(arc_circle_op("0:0", [x, -1100.0], 350.0, 9));
        ops_1f.push(text_op("0:0", [x - 100.0, -1200.0], lbl));
    }
    for (lbl, y) in [("Y1", 0.0), ("Y2", 3640.0)] {
        ops_1f.push(line_op("0:0", [-1100.0, y], [7800.0, y]));
        ops_1f.push(arc_circle_op("0:0", [-1100.0, y], 350.0, 9));
        ops_1f.push(text_op("0:0", [-1200.0, y - 100.0], lbl));
    }

    // 2F (5460x3640 => 1820mm 下屋 setback on east 5460..7280) + 吹抜 over LDK + non-direct partition at x=1820
    let mut ops_2f = Vec::new();
    let [sx, sy] = shift_2f.unwrap_or([0.0, 0.0]);
    let sline = |a: [f64; 2], b: [f64; 2]| line_op("0:1", [a[0] + sx, a[1] + sy], [b[0] + sx, b[1] + sy]);
    let stext = |p: [f64; 2], t: &str| text_op("0:D", [p[0] + sx, p[1] + sy], t);

    // Outer 2F box: x = 0..5460, y = 0..3640
    ops_2f.push(sline([-60.0, -60.0], [5520.0, -60.0]));
    ops_2f.push(sline([5520.0, -60.0], [5520.0, 3700.0]));
    ops_2f.push(sline([5520.0, 3700.0], [-60.0, 3700.0]));
    ops_2f.push(sline([-60.0, 3700.0], [-60.0, -60.0]));
    // Room 1 (x: 60..1760, y: 60..3580) -> 吹抜
    ops_2f.push(sline([60.0, 60.0], [1760.0, 60.0]));
    ops_2f.push(sline([1760.0, 60.0], [1760.0, 3580.0]));
    ops_2f.push(sline([1760.0, 3580.0], [60.0, 3580.0]));
    ops_2f.push(sline([60.0, 3580.0], [60.0, 60.0]));
    // Room 2 (x: 1880..3580, y: 60..3580) -> 主寝室 (partition x=1820 has NO 1F wall underneath!)
    ops_2f.push(sline([1880.0, 60.0], [3580.0, 60.0]));
    ops_2f.push(sline([3580.0, 60.0], [3580.0, 3580.0]));
    ops_2f.push(sline([3580.0, 3580.0], [1880.0, 3580.0]));
    ops_2f.push(sline([1880.0, 3580.0], [1880.0, 60.0]));
    // Room 3 (x: 3700..5400, y: 60..3580) -> 階段 + ホール
    ops_2f.push(sline([3700.0, 60.0], [5400.0, 60.0]));
    ops_2f.push(sline([5400.0, 60.0], [5400.0, 3580.0]));
    ops_2f.push(sline([5400.0, 3580.0], [3700.0, 3580.0]));
    ops_2f.push(sline([3700.0, 3580.0], [3700.0, 60.0]));
    for k in 0..7 {
        let tx = 3900.0 + k as f64 * 220.0;
        ops_2f.push(sline([tx, 2100.0], [tx, 3100.0]));
    }
    ops_2f.push(stext([800.0, 1800.0], "吹抜"));
    ops_2f.push(stext([2600.0, 1800.0], "主寝室"));
    ops_2f.push(stext([4400.0, 2700.0], "階段"));
    ops_2f.push(stext([200.0, 4200.0], "2階平面図"));
    for (lbl, x) in [("X1", 0.0), ("X2", 3640.0)] {
        ops_2f.push(line_op("0:0", [x + sx, -1100.0 + sy], [x + sx, 4200.0 + sy]));
        ops_2f.push(arc_circle_op("0:0", [x + sx, -1100.0 + sy], 350.0, 9));
        ops_2f.push(text_op("0:0", [x + sx - 100.0, -1200.0 + sy], lbl));
    }
    for (lbl, y) in [("Y1", 0.0), ("Y2", 3640.0)] {
        ops_2f.push(line_op("0:0", [-1100.0 + sx, y + sy], [6000.0 + sx, y + sy]));
        ops_2f.push(arc_circle_op("0:0", [-1100.0 + sx, y + sy], 350.0, 9));
        ops_2f.push(text_op("0:0", [-1200.0 + sx, y + sy - 100.0], lbl));
    }

    if let Some(base_y) = sec_y {
        let mut sline_y = |y_off: f64, lbl: &str| {
            let y = base_y + y_off;
            ops_1f.push(line_op("0:1", [-500.0, y], [8000.0, y]));
            ops_1f.push(text_op("0:D", [-400.0, y + 100.0], lbl));
        };
        sline_y(0.0, "設計GL GL±0");
        sline_y(500.0, "1FL GL+500");
        sline_y(3350.0, "2FL GL+3,350");
        sline_y(6000.0, "軒高 GL+6,000");
        ops_1f.push(line_op("0:1", [0.0, base_y], [0.0, base_y + 6200.0]));
        ops_1f.push(line_op("0:1", [7280.0, base_y], [7280.0, base_y + 6200.0]));
        ops_1f.push(text_op("0:D", [2500.0, base_y + 6600.0], "断面図"));
        ops_1f.push(text_op("0:D", [3500.0, base_y + 1800.0], "4寸勾配"));
        let _ = push_double_wall;
    }

    (ops_1f, ops_2f)
}

#[test]
fn japanese_910_grid_and_multistory_l3_single_sheet() {
    let blank = blank_jww(700, 100.0);
    let (mut ops_1f, ops_2f) = build_multistory_ops(Some([16000.0, 0.0]), Some(-12000.0));
    ops_1f.extend(ops_2f);
    let (sheet_bytes, _) = apply_ops_bytes(&blank, &ops_1f, "build L3 sheet").unwrap();

    let building = ir::build_building_ir(&sheet_bytes, Some("wooden_910.jww")).unwrap();
    let summary = building.get("summary").unwrap();
    assert_eq!(summary.get("stories").and_then(Value::as_f64), Some(2.0));
    assert_eq!(summary.get("moduleMm").and_then(Value::as_f64), Some(910.0));

    let asm = building.get("assembly").unwrap();
    assert_eq!(
        asm.get("module").and_then(|m| m.get("kind")).and_then(Value::as_str),
        Some("shaku-910")
    );
    let stories = asm.get("stories").and_then(Value::as_arr).unwrap();
    assert_eq!(stories.len(), 2);
    assert_eq!(stories[0].get("id").and_then(Value::as_str), Some("1F"));
    assert_eq!(stories[0].get("elevationFlMm").and_then(Value::as_f64), Some(500.0));
    assert_eq!(stories[0].get("ceilingHeightMm").and_then(Value::as_f64), Some(2400.0));
    assert_eq!(stories[1].get("id").and_then(Value::as_str), Some("2F"));
    assert_eq!(stories[1].get("elevationFlMm").and_then(Value::as_f64), Some(3350.0));
    assert_eq!(
        stories[1]
            .get("registration")
            .and_then(|r| r.get("method"))
            .and_then(Value::as_str),
        Some("grid-labels")
    );
    let off_2f = stories[1]
        .get("registration")
        .and_then(|r| r.get("offset"))
        .and_then(Value::as_arr)
        .unwrap();
    assert_eq!(off_2f[0].as_f64(), Some(-16000.0));

    let links = asm.get("verticalLinks").and_then(Value::as_arr).unwrap();
    assert!(
        links.iter().any(|l| l.get("kind").and_then(Value::as_str) == Some("void")),
        "expected double-height void link between 1F LDK and 2F 吹抜: {links:?}"
    );
    assert!(
        links.iter().any(|l| l.get("kind").and_then(Value::as_str) == Some("stair")),
        "expected stair vertical link between 1F and 2F"
    );
    assert!(
        links.iter().any(|l| l.get("kind").and_then(Value::as_str) == Some("floor-ceiling")),
        "expected floor-ceiling overlap link"
    );

    let env = asm.get("envelope").unwrap();
    let lower_roof = env.get("lowerRoofAreaM2").and_then(Value::as_f64).unwrap_or(0.0);
    let upper_roof = env.get("upperRoofAreaM2").and_then(Value::as_f64).unwrap_or(0.0);
    assert!(lower_roof > 4.0, "expected 下屋 lowerRoofAreaM2 > 4.0, got {lower_roof}");
    assert!(upper_roof > 12.0, "expected upperRoofAreaM2 > 12.0, got {upper_roof}");

    let sc = asm.get("structuralCheck").unwrap();
    let ratio = sc.get("wallDirectRatio").and_then(Value::as_f64).unwrap_or(0.0);
    assert!(
        ratio > 0.3 && ratio < 0.99,
        "expected partial 2F/1F wallDirectRatio due to non-direct partition wall, got {ratio}"
    );
    let unsupported = sc
        .get("unsupportedUpperWalls")
        .and_then(Value::as_arr)
        .unwrap();
    assert!(!unsupported.is_empty(), "expected unsupportedUpperWalls to flag x=1820 wall");

    // Verify CompanionMode::Overlay output
    let dir = temp_dir("l3_overlay");
    let src_path = dir.join("multi.jww");
    let overlay_path = dir.join("overlay.jww");
    std::fs::write(&src_path, &sheet_bytes).unwrap();
    let comp = create_companion_file(
        src_path.to_str().unwrap(),
        overlay_path.to_str().unwrap(),
        CompanionMode::Overlay,
        false,
        None,
        &[],
    )
    .unwrap();
    assert_eq!(comp.get("mode").and_then(Value::as_str), Some("overlay"));
    assert!(comp.get("entities").and_then(Value::as_f64).unwrap_or(0.0) >= 20.0);
    let overlay_doc = decode(&std::fs::read(&overlay_path).unwrap(), None).unwrap();
    assert!(overlay_doc.partial.is_none());
    let _ = std::fs::remove_dir_all(&dir);
}

#[test]
fn multifile_1f_jww_and_2f_jwc_assembly_and_uvalue_loop() {
    let dir = temp_dir("multifile_l3");
    let blank = blank_jww(700, 100.0);
    let (ops_1f, ops_2f) = build_multistory_ops(None, None);

    let (jww_1f, _) = apply_ops_bytes(&blank, &ops_1f, "build 1f").unwrap();
    let (jww_2f, _) = apply_ops_bytes(&blank, &ops_2f, "build 2f").unwrap();
    let jwc_2f = JwcFile::from_jww_bytes(&jww_2f).unwrap().write().unwrap();

    let p_1f = dir.join("1f.jww");
    let p_2f = dir.join("2f.jwc");
    std::fs::write(&p_1f, &jww_1f).unwrap();
    std::fs::write(&p_2f, &jwc_2f).unwrap();

    let u_plugin = repo_root().join("plugins/examples/uvalue_plugin.py");
    let out_jww = dir.join("1f_uvalue.jww");
    let u_cmd = format!(r#"{} "{}""#, python_exe(), u_plugin.display());
    let extra_vec = vec![p_2f.to_string_lossy().into_owned()];

    let res = run_loop(&LoopConfig {
        input_file: p_1f.to_str().unwrap(),
        extra_files: &extra_vec,
        plugin_cmd: &u_cmd,
        out_jww: Some(out_jww.to_str().unwrap()),
        companion_dir: None,
        report_path: None,
        params: Obj::new().into(),
        max_iterations: 2,
    })
    .unwrap();

    assert_eq!(res.get("converged"), Some(&Value::Bool(true)));
    let results = res.get("results").unwrap();
    assert_eq!(results.get("stories").and_then(Value::as_f64), Some(2.0));
    let ua = results.get("uaValueWM2K").and_then(Value::as_f64).unwrap_or(0.0);
    assert!(ua > 0.0 && ua < 2.0, "expected valid L3 UA value, got {ua}");
    assert!(results.get("insulationGrade").and_then(Value::as_str).is_some());
    assert!(out_jww.exists());

    let _ = std::fs::remove_dir_all(&dir);
}


#[test]
fn sen_sim_stage1_recommend_and_stage2_apply_with_pdf() {
    let dir = temp_dir("sen_sim_2stage");
    let blank = blank_jww(700, 100.0);
    let (mut ops_1f, ops_2f) = build_multistory_ops(Some([16000.0, 0.0]), Some(-12000.0));
    ops_1f.extend(ops_2f);
    let (sheet_bytes, _) = apply_ops_bytes(&blank, &ops_1f, "build L3 house for sen_sim").unwrap();

    let src = dir.join("house_l3.jww");
    std::fs::write(&src, &sheet_bytes).unwrap();
    let plugin_path = repo_root().join("plugins/sen_sim/cli_plugin.py");
    let cmd = format!(r#"{} "{}""#, python_exe(), plugin_path.display());

    // Stage 1: Non-destructive A/B/C grille recommendations + PDF report + companion sheet
    let pdf1 = dir.join("stage1_report.pdf");
    let cdir1 = dir.join("comp_stage1");
    let rep1 = dir.join("rep1.json");
    let res1 = run_loop(&LoopConfig {
        input_file: src.to_str().unwrap(),
        extra_files: &[],
        plugin_cmd: &cmd,
        out_jww: None,
        companion_dir: Some(cdir1.to_str().unwrap()),
        report_path: Some(rep1.to_str().unwrap()),
        params: Obj::new()
            .with("city", "札幌")
            .with("mode", "both")
            .with("preview", true)
            .with("pdfOut", pdf1.to_str().unwrap())
            .into(),
        max_iterations: 4,
    })
    .unwrap();
    assert_eq!(res1.get("converged"), Some(&Value::Bool(true)));
    assert_eq!(res1.get("iterationCount").and_then(Value::as_f64), Some(1.0));
    let r1 = res1.get("results").unwrap();
    assert!(r1.get("uaValueWM2K").and_then(Value::as_f64).unwrap_or(0.0) > 0.0);
    assert!(r1.get("etaAC").and_then(Value::as_f64).unwrap_or(0.0) > 0.0);
    assert!(r1.get("heating").and_then(|h| h.get("totalLoadW")).and_then(Value::as_f64).unwrap_or(0.0) > 0.0);
    assert!(r1.get("cooling").and_then(|c| c.get("totalLoadW")).and_then(Value::as_f64).unwrap_or(0.0) < 0.0);
    let rec_rooms = r1
        .get("recommendations")
        .and_then(|rc| rc.get("rooms"))
        .and_then(Value::as_arr)
        .unwrap();
    assert!(!rec_rooms.is_empty(), "expected room recommendations");
    assert_eq!(
        rec_rooms[0]
            .get("options")
            .and_then(Value::as_arr)
            .map(|o| o.len()),
        Some(3)
    );
    assert!(cdir1.join("sim_recommend_abc.jww").exists());
    let pdf1_bytes = std::fs::read(&pdf1).unwrap();
    assert!(pdf1_bytes.starts_with(b"%PDF-"), "stage1.pdf must be a valid PDF");

    // Stage 2: Designer selects Option A -> pass 1 drafts [床ガラリ-A], pass 2 verifies & emits PDF + sheets
    let out2 = dir.join("house_stage2.jww");
    let cdir2 = dir.join("comp_stage2");
    let pdf2 = dir.join("stage2_report.pdf");
    let res2 = run_loop(&LoopConfig {
        input_file: src.to_str().unwrap(),
        extra_files: &[],
        plugin_cmd: &cmd,
        out_jww: Some(out2.to_str().unwrap()),
        companion_dir: Some(cdir2.to_str().unwrap()),
        report_path: None,
        params: Obj::new()
            .with("city", "札幌")
            .with("mode", "both")
            .with("applyOption", "A")
            .with("preview", true)
            .with("pdfOut", pdf2.to_str().unwrap())
            .into(),
        max_iterations: 4,
    })
    .unwrap();
    assert_eq!(res2.get("converged"), Some(&Value::Bool(true)));
    assert_eq!(res2.get("iterationCount").and_then(Value::as_f64), Some(2.0));
    let committed = res2
        .get("results")
        .and_then(|r| r.get("committedGrilles"))
        .and_then(Value::as_arr)
        .unwrap();
    assert!(!committed.is_empty(), "pass 2 must detect drafted [床ガラリ-A] labels");
    assert!(out2.exists());
    assert!(cdir2.join("sim_heating.jww").exists());
    assert!(cdir2.join("sim_cooling.jww").exists());
    let pdf2_bytes = std::fs::read(&pdf2).unwrap();
    assert!(pdf2_bytes.starts_with(b"%PDF-"), "stage2.pdf must be a valid PDF");

    let _ = std::fs::remove_dir_all(&dir);
}

#[test]
fn sen_sim_v2_strict_gate_and_foundation_proof() {
    let dir = temp_dir("sen_sim_v2_strict");
    let blank = blank_jww(700, 100.0);
    let (mut ops_house, ops_2f) = build_multistory_ops(Some([16000.0, 0.0]), Some(-12000.0));
    ops_house.extend(ops_2f);
    // Add insulation & section notes to house sheet
    ops_house.push(text_op("0:D", [200.0, -10200.0], "排気塔 GL+6,200"));
    ops_house.push(text_op("0:D", [200.0, -10600.0], "軒の出=600"));
    ops_house.push(text_op("0:D", [8200.0, 3200.0], "グラスウール t=105+外張硬質ウレタンパネル t=60"));
    ops_house.push(text_op("0:D", [8200.0, 2900.0], "吹込用グラスウール-18k t=300"));
    ops_house.push(text_op("0:D", [8200.0, 2600.0], "基礎断熱 XPS3種 t=100"));
    let (house_bytes, _) = apply_ops_bytes(&blank, &ops_house, "build v2 house").unwrap();
    let house_path = dir.join("house_v2.jww");
    std::fs::write(&house_path, &house_bytes).unwrap();

    let plugin_path = repo_root().join("plugins/sen_sim/cli_plugin.py");
    let cmd = format!(r#"{} "{}""#, python_exe(), plugin_path.display());

    // 1. Strict mode WITHOUT foundation plan must block cleanly with INPUT_INCOMPLETE
    let blocked_pdf = dir.join("should_not_exist.pdf");
    let blocked_res = run_loop(&LoopConfig {
        input_file: house_path.to_str().unwrap(),
        extra_files: &[],
        plugin_cmd: &cmd,
        out_jww: None,
        companion_dir: None,
        report_path: None,
        params: Obj::new()
            .with("city", "札幌")
            .with("pdfOut", blocked_pdf.to_str().unwrap())
            .into(),
        max_iterations: 2,
    })
    .unwrap();
    let r_blk = blocked_res.get("results").unwrap();
    assert_eq!(r_blk.get("status").and_then(Value::as_str), Some("INPUT_INCOMPLETE"));
    assert!(!blocked_pdf.exists(), "strict incomplete run must not emit SIM結果.pdf");

    // 2. Build a synthetic 基礎伏図 (with 布基礎 wall, 人通口 gap, 給気室/熱源室/床下AC, 通り芯)
    let mut ops_fnd = vec![
        line_op("0:1", [-60.0, -60.0], [7340.0, -60.0]),
        line_op("0:1", [7340.0, -60.0], [7340.0, 3700.0]),
        line_op("0:1", [7340.0, 3700.0], [-60.0, 3700.0]),
        line_op("0:1", [-60.0, 3700.0], [-60.0, -60.0]),
        // Bay 1: 給気室 + 熱源室 (left: 60..3580) with 人通口 opening in wall x=3640
        line_op("0:1", [60.0, 60.0], [3580.0, 60.0]),
        line_op("0:1", [3580.0, 60.0], [3580.0, 1400.0]),
        line_op("0:1", [3580.0, 2200.0], [3580.0, 3580.0]),
        line_op("0:1", [3580.0, 3580.0], [60.0, 3580.0]),
        line_op("0:1", [60.0, 3580.0], [60.0, 60.0]),
        // Bay 2: 東側床下 (3700..7220)
        line_op("0:1", [3700.0, 60.0], [7220.0, 60.0]),
        line_op("0:1", [7220.0, 60.0], [7220.0, 3580.0]),
        line_op("0:1", [7220.0, 3580.0], [3700.0, 3580.0]),
        line_op("0:1", [3700.0, 3580.0], [3700.0, 2200.0]),
        line_op("0:1", [3700.0, 1400.0], [3700.0, 60.0]),
        text_op("0:D", [200.0, 4200.0], "基礎伏図 (布基礎)"),
        text_op("0:D", [1400.0, 1800.0], "熱源室 床下AC"),
        text_op("0:D", [5200.0, 1800.0], "床下 人通口"),
        text_op("0:D", [5200.0, 900.0], "耐圧版 土間コン"),
    ];
    for (lbl, x) in [("X1", 0.0), ("X2", 3640.0), ("X3", 7280.0)] {
        ops_fnd.push(line_op("0:0", [x, -1100.0], [x, 4200.0]));
        ops_fnd.push(arc_circle_op("0:0", [x, -1100.0], 350.0, 9));
        ops_fnd.push(text_op("0:0", [x - 100.0, -1200.0], lbl));
    }
    for (lbl, y) in [("Y1", 0.0), ("Y2", 3640.0)] {
        ops_fnd.push(line_op("0:0", [-1100.0, y], [7800.0, y]));
        ops_fnd.push(arc_circle_op("0:0", [-1100.0, y], 350.0, 9));
        ops_fnd.push(text_op("0:0", [-1200.0, y - 100.0], lbl));
    }
    let (fnd_bytes, _) = apply_ops_bytes(&blank, &ops_fnd, "build fnd").unwrap();
    let fnd_path = dir.join("fnd_v2.jww");
    std::fs::write(&fnd_path, &fnd_bytes).unwrap();

    let proof_pdf = dir.join("proof.pdf");
    let sim_pdf = dir.join("sim_v2.pdf");
    let sim_xlsx = dir.join("kenzan_v2.xlsx");
    let ok_res = run_loop(&LoopConfig {
        input_file: house_path.to_str().unwrap(),
        extra_files: &[fnd_path.to_str().unwrap().to_owned()],
        plugin_cmd: &cmd,
        out_jww: None,
        companion_dir: None,
        report_path: None,
        params: Obj::new()
            .with("city", "東京")
            .with("heatSourceTempC", 30.0)
            .with("proofPdfOut", proof_pdf.to_str().unwrap())
            .with("pdfOut", sim_pdf.to_str().unwrap())
            .with("xlsxOut", sim_xlsx.to_str().unwrap())
            .into(),
        max_iterations: 2,
    })
    .unwrap();
    let r_ok = ok_res.get("results").unwrap();
    assert_eq!(
        r_ok.get("status").and_then(Value::as_str),
        Some("VERIFIED_COMPLETE"),
        "unexpected inputGate: {:?}",
        r_ok.get("inputGate")
    );
    assert_eq!(
        r_ok.get("foundationAudit").and_then(|f| f.get("source")).and_then(Value::as_str),
        Some("cad_foundation")
    );
    assert!(std::fs::read(&proof_pdf).unwrap().starts_with(b"%PDF-"));
    assert!(std::fs::read(&sim_pdf).unwrap().starts_with(b"%PDF-"));
    assert!(sim_xlsx.exists());

    let _ = std::fs::remove_dir_all(&dir);
}


#[test]
fn e2e_adversarial_corrupted_inputs_zero_panic() {
    let mut nan_jwc = JwcFile::new_with_scale(100.0, true);
    nan_jwc.texts.push(JwcText {
        start: [f32::NAN, 100.0],
        end: [200.0, f32::INFINITY],
        style: 3,
        layer: 0x0D,
        flags: 0,
        content: JwcString::new("NaNText"),
    });
    nan_jwc.lines.push(JwcLine {
        start: [f32::NAN, 0.0],
        end: [1000.0, 0.0],
        attributes: JwcAttributes {
            style: 1,
            color: 2,
            layer: 0x01,
            spare: 0,
            flags: 0,
        },
    });
    let nan_jwc_bytes = nan_jwc.write().unwrap();

    let bad_inputs: Vec<(&str, Vec<u8>)> = vec![
        ("empty", vec![]),
        ("garbage", b"NOT_A_CAD_FILE_12345".to_vec()),
        ("truncated_jww", b"JwwData.\x01\x00\x00\x00truncated".to_vec()),
        ("truncated_jwc", b"jw_cad(c)data_short_header".to_vec()),
        ("nan_jwc", nan_jwc_bytes),
    ];

    for (tag, bytes) in bad_inputs {
        let _ = detect_format(&bytes);
        let _ = decode(&bytes, None);
        let _ = JwcFile::read(&bytes);
        let _ = inspect_any(&bytes);
        let _ = ir::build_building_ir(&bytes, Some(tag));
    }
}

#[test]
fn e2e_meter_module_1000_and_untitled_story_disambiguation() {
    let blank = blank_jww(700, 100.0);
    // Single 1000mm-module plan (0..8000 x 0..4000, walls at x=0, 4000, 8000 and y=0, 4000)
    let mut ops_m = vec![
        line_op("0:1", [-60.0, -60.0], [8060.0, -60.0]),
        line_op("0:1", [8060.0, -60.0], [8060.0, 4060.0]),
        line_op("0:1", [8060.0, 4060.0], [-60.0, 4060.0]),
        line_op("0:1", [-60.0, 4060.0], [-60.0, -60.0]),
        line_op("0:1", [60.0, 60.0], [3940.0, 60.0]),
        line_op("0:1", [3940.0, 60.0], [3940.0, 3940.0]),
        line_op("0:1", [3940.0, 3940.0], [60.0, 3940.0]),
        line_op("0:1", [60.0, 3940.0], [60.0, 60.0]),
        line_op("0:1", [4060.0, 60.0], [7940.0, 60.0]),
        line_op("0:1", [7940.0, 60.0], [7940.0, 3940.0]),
        line_op("0:1", [7940.0, 3940.0], [4060.0, 3940.0]),
        line_op("0:1", [4060.0, 3940.0], [4060.0, 60.0]),
        text_op("0:D", [1600.0, 2000.0], "LDK"),
        text_op("0:D", [5600.0, 2000.0], "玄関"),
        text_op("0:D", [200.0, 4500.0], "1階平面図"),
    ];
    let (m_bytes, _) = apply_ops_bytes(&blank, &ops_m, "meter module plan").unwrap();
    let m_ir = ir::build_building_ir(&m_bytes, Some("meter.jww")).unwrap();
    let mg = m_ir
        .get("assembly")
        .and_then(|a| a.get("module"))
        .unwrap();
    assert_eq!(mg.get("kind").and_then(Value::as_str), Some("meter-1000"));
    assert_eq!(mg.get("halfModuleMm").and_then(Value::as_f64), Some(500.0));

    // Add a second untitled plan offset +18000mm (3 rooms, no sheet title) -> must disambiguate to ["1F", "2F"]
    let ox = 18000.0;
    ops_m.extend(vec![
        line_op("0:1", [ox - 60.0, -60.0], [ox + 8060.0, -60.0]),
        line_op("0:1", [ox + 8060.0, -60.0], [ox + 8060.0, 4060.0]),
        line_op("0:1", [ox + 8060.0, 4060.0], [ox - 60.0, 4060.0]),
        line_op("0:1", [ox - 60.0, 4060.0], [ox - 60.0, -60.0]),
        line_op("0:1", [ox + 60.0, 60.0], [ox + 3940.0, 60.0]),
        line_op("0:1", [ox + 3940.0, 60.0], [ox + 3940.0, 3940.0]),
        line_op("0:1", [ox + 3940.0, 3940.0], [ox + 60.0, 3940.0]),
        line_op("0:1", [ox + 60.0, 3940.0], [ox + 60.0, 60.0]),
        line_op("0:1", [ox + 4060.0, 60.0], [ox + 7940.0, 60.0]),
        line_op("0:1", [ox + 7940.0, 60.0], [ox + 7940.0, 1940.0]),
        line_op("0:1", [ox + 7940.0, 1940.0], [ox + 4060.0, 1940.0]),
        line_op("0:1", [ox + 4060.0, 1940.0], [ox + 4060.0, 60.0]),
        line_op("0:1", [ox + 4060.0, 2060.0], [ox + 7940.0, 2060.0]),
        line_op("0:1", [ox + 7940.0, 2060.0], [ox + 7940.0, 3940.0]),
        line_op("0:1", [ox + 7940.0, 3940.0], [ox + 4060.0, 3940.0]),
        line_op("0:1", [ox + 4060.0, 3940.0], [ox + 4060.0, 2060.0]),
        text_op("0:D", [ox + 1600.0, 2000.0], "主寝室"),
        text_op("0:D", [ox + 5600.0, 1000.0], "洋室"),
        text_op("0:D", [ox + 5600.0, 3000.0], "階段"),
    ]);
    let (two_bytes, _) = apply_ops_bytes(&blank, &ops_m, "two-view untitled 2F").unwrap();
    let two_ir = ir::build_building_ir(&two_bytes, Some("untitled_pair.jww")).unwrap();
    let stories = two_ir
        .get("assembly")
        .and_then(|a| a.get("stories"))
        .and_then(Value::as_arr)
        .unwrap();
    let ids: Vec<&str> = stories
        .iter()
        .filter_map(|s| s.get("id").and_then(Value::as_str))
        .collect();
    assert_eq!(ids, vec!["1F", "2F"]);
}

#[test]
fn e2e_non_destructive_overwrite_refusal() {
    let dir = temp_dir("no_overwrite");
    let src = dir.join("orig.jww");
    let orig_bytes = make_two_room_plan_jww();
    std::fs::write(&src, &orig_bytes).unwrap();
    let orig_hash = sha256_hex(&orig_bytes);

    let comp_same = create_companion_file(
        src.to_str().unwrap(),
        src.to_str().unwrap(),
        CompanionMode::Clone,
        false,
        None,
        &[],
    );
    assert!(comp_same.is_err(), "companion must refuse overwriting input");

    let existing = dir.join("existing.jww");
    std::fs::write(&existing, b"keep-me").unwrap();
    let step = sen_engine::draft::DraftStep {
        cmd: "patch".to_owned(),
        params: Some(Obj::new().with("ops", Value::Arr(vec![])).into()),
    };
    let draft_exists = sen_engine::draft::draft_file(
        src.to_str().unwrap(),
        &[step],
        Some(existing.to_str().unwrap()),
    );
    assert!(draft_exists.is_err(), "draft must refuse overwriting existing file");
    assert_eq!(sha256_hex(&std::fs::read(&src).unwrap()), orig_hash);
    assert_eq!(std::fs::read(&existing).unwrap(), b"keep-me");

    let _ = std::fs::remove_dir_all(&dir);
}

#[test]
fn e2e_cli_and_dual_framing_mcp_subprocess() {
    use std::io::{BufRead, BufReader, Read, Write};
    use std::process::{Command, Stdio};

    let bin = env!("CARGO_BIN_EXE_sen");
    let dir = temp_dir("cli_mcp");
    let sample = dir.join("sample.jww");
    std::fs::write(&sample, make_two_room_plan_jww()).unwrap();

    // 1. CLI --version & inspect
    let ver = Command::new(bin).arg("--version").output().unwrap();
    assert!(ver.status.success());
    assert!(String::from_utf8_lossy(&ver.stdout).contains("sen"));

    let insp = Command::new(bin)
        .args(["inspect", sample.to_str().unwrap()])
        .output()
        .unwrap();
    assert!(insp.status.success());
    let insp_json = sen_core::json::parse(&String::from_utf8_lossy(&insp.stdout)).unwrap();
    assert_eq!(insp_json.get("format").and_then(Value::as_str), Some("jww"));

    // 2. MCP JSONL framing: initialize, ping, resources/list, prompts/list, tools/call(sen_inspect)
    let mut child = Command::new(bin)
        .arg("mcp")
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .spawn()
        .unwrap();
    {
        let mut stdin = child.stdin.take().unwrap();
        let reqs: [Value; 6] = [
            Obj::new().with("jsonrpc", "2.0").with("id", 1).with("method", "initialize").into(),
            Obj::new().with("jsonrpc", "2.0").with("method", "notifications/initialized").into(),
            Obj::new().with("jsonrpc", "2.0").with("id", 2).with("method", "ping").into(),
            Obj::new().with("jsonrpc", "2.0").with("id", 3).with("method", "resources/list").into(),
            Obj::new().with("jsonrpc", "2.0").with("id", 4).with("method", "prompts/list").into(),
            Obj::new()
                .with("jsonrpc", "2.0")
                .with("id", 5)
                .with("method", "tools/call")
                .with(
                    "params",
                    Obj::new()
                        .with("name", "sen_inspect")
                        .with("arguments", Obj::new().with("file", sample.to_str().unwrap())),
                )
                .into(),
        ];
        for r in reqs {
            writeln!(stdin, "{}", r.stringify()).unwrap();
        }
    }
    let out = child.wait_with_output().unwrap();
    assert!(out.status.success());
    let lines: Vec<Value> = String::from_utf8_lossy(&out.stdout)
        .lines()
        .filter(|l| !l.trim().is_empty())
        .map(|l| sen_core::json::parse(l).unwrap())
        .collect();
    assert_eq!(lines.len(), 5);
    assert_eq!(lines[0].get("id").and_then(Value::as_f64), Some(1.0));
    assert_eq!(lines[1].get("id").and_then(Value::as_f64), Some(2.0));
    assert!(lines[2].get("result").and_then(|r| r.get("resources")).is_some());
    assert!(lines[3].get("result").and_then(|r| r.get("prompts")).is_some());
    let tool_txt = lines[4]
        .get("result")
        .and_then(|r| r.get("content"))
        .and_then(Value::as_arr)
        .and_then(|a| a.first())
        .and_then(|c| c.get("text"))
        .and_then(Value::as_str)
        .unwrap();
    assert!(tool_txt.contains(r#""format":"jww""#));

    // 3. MCP Content-Length LSP framing
    let mut framed_child = Command::new(bin)
        .arg("mcp")
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .spawn()
        .unwrap();
    {
        let mut stdin = framed_child.stdin.take().unwrap();
        let req_str = Value::from(
            Obj::new()
                .with("jsonrpc", "2.0")
                .with("id", 99)
                .with("method", "ping"),
        )
        .stringify();
        write!(stdin, "Content-Length: {}
Content-Type: application/json

{}", req_str.len(), req_str).unwrap();
    }
    let mut stdout = BufReader::new(framed_child.stdout.take().unwrap());
    let mut hdr = String::new();
    stdout.read_line(&mut hdr).unwrap();
    assert!(hdr.to_ascii_lowercase().starts_with("content-length:"));
    let n: usize = hdr.split_once(':').unwrap().1.trim().parse().unwrap();
    let mut blank = String::new();
    stdout.read_line(&mut blank).unwrap();
    let mut body = vec![0u8; n];
    stdout.read_exact(&mut body).unwrap();
    let framed_json = sen_core::json::parse(&String::from_utf8(body).unwrap()).unwrap();
    assert_eq!(framed_json.get("id").and_then(Value::as_f64), Some(99.0));
    let _ = framed_child.wait();

    let _ = std::fs::remove_dir_all(&dir);
}


#[test]
fn e2e_corrupted_cp932_layer_name_and_lossless_roundtrip() {
    let raw = make_two_room_plan_jww();
    // Inject a recognizable 7-byte CP932 name in unused layer slot, or replace a layer name CString
    // Search for default "ﾚｲﾔ-1" / "グループ" or directly patch a CString header entry via decode->mutate->reencode then corrupt tail
    let mut doc = decode(&raw, None).unwrap();
    // Verify clean lossless round-trip first
    assert_eq!(encode(&doc, &raw).unwrap(), raw);

    // Replace raw CString payload bytes for "壁" with "壁\0" + invalid CP932 bytes [0xe2, 0x8f, 0x95, 0x90, 0xfc]
    // Make same length or test clean header name helper directly on decoded doc
    let _ = doc.header.layer_name(1, 0);
    // Construct JWW with raw bytes in m_strMemo / header containing NUL + invalid trailing CP932
    let marker = b"\x05\x95\xe2\x00\xe2\x8f";
    if let Some(pos) = raw.windows(5).position(|w| w == b"JwwDa") {
        assert_eq!(pos, 0);
    }
    // Directly test Reader::cstring NUL sanitization + replacement-char rejection
    doc.header.fields.insert(
        "m_aStrLayName",
        (0..256)
            .map(|idx| {
                let txt = if idx == 16 {
                    "竢武\u{FFFD}".to_owned()
                } else if idx == 17 {
                    "正常名\0trash".to_owned()
                } else {
                    String::new()
                };
                sen_codec::header::HVal::Str(sen_codec::archive::JStr::new(txt))
            })
            .collect(),
    );
    assert_eq!(doc.header.layer_name(1, 0), "");
    assert_eq!(doc.header.layer_name(1, 1), "正常名");
    let _ = marker;
}

#[test]
fn e2e_jwcad_superscript_and_outlier_coord_guard() {
    let blank = blank_jww(700, 100.0);
    let mut ops = vec![
        line_op("0:1", [0.0, 0.0], [7280.0, 0.0]),
        line_op("0:1", [7280.0, 0.0], [7280.0, 3640.0]),
        line_op("0:1", [7280.0, 3640.0], [0.0, 3640.0]),
        line_op("0:1", [0.0, 3640.0], [0.0, 0.0]),
        line_op("0:1", [120.0, 120.0], [7160.0, 120.0]),
        line_op("0:1", [7160.0, 120.0], [7160.0, 3520.0]),
        line_op("0:1", [7160.0, 3520.0], [120.0, 3520.0]),
        line_op("0:1", [120.0, 3520.0], [120.0, 120.0]),
        text_op("0:D", [1500.0, 1800.0], "LDK"),
        text_op("0:D", [1500.0, 1400.0], "12.50ｍ^u2"),
        text_op("0:D", [200.0, 4200.0], "1階平面図"),
        // Extreme export outlier coordinate (-6.5e7 mm)
        line_op("0:3", [-65_070_057.0, -89_491_107.0], [-65_060_000.0, -89_490_000.0]),
    ];
    let (bytes, _) = apply_ops_bytes(&blank, &ops, "outlier & superscript test").unwrap();
    let _ = &mut ops;

    // Verify ^u2 folded properly
    assert_eq!(understand::prim::fold(" 3.519ｍ^u2 "), "3.519m2");
    assert_eq!(understand::plan::stated_area(&understand::prim::fold("3.519ｍ^u2")), Some(3.519));

    // Verify outlier does not poison query summary bbox
    let q_sum = query::read_local(&bytes, "summary", &Obj::new()).unwrap();
    let bb = q_sum
        .get("summary")
        .and_then(|s| s.get("bbox"))
        .and_then(Value::as_arr)
        .unwrap();
    for v in bb {
        assert!(v.as_f64().unwrap().abs() <= 1e7, "outlier poisoned summary bbox: {v:?}");
    }
}

#[test]
fn e2e_sen_diff_pair_overlay_and_overlay_target_routing() {
    use sen_understand::diff::{audit_overlay, diff_pair};

    let before_bytes = make_two_room_plan_jww();
    // Add ventilation annotations + exterior margin legend column onto layer 0:D (avoiding 0:5/0:6)
    let after_ops = vec![
        line_op("0:D", [3200.0, 1800.0], [9200.0, 1800.0]),
        line_op("0:D", [9200.0, 1800.0], [9200.0, 1400.0]),
        text_op("0:D", [9200.0, 2400.0], "床ガラリ：W150*L693"),
        text_op("0:D", [9200.0, 1800.0], "排気グリル：150φ"),
        text_op("0:D", [9200.0, 1200.0], "給気口：150φ"),
        text_op("0:D", [9800.0, 1000.0], "※同等製品でも可"),
    ];
    let (after_bytes, _) = apply_ops_bytes(&before_bytes, &after_ops, "add vent overlay").unwrap();

    // 1. Pair diff
    let pair_res = diff_pair(&before_bytes, &after_bytes, Some("b.jww"), Some("a.jww")).unwrap();
    assert_eq!(pair_res.get("mode").and_then(Value::as_str), Some("pair"));
    assert_eq!(pair_res.get("addedEntities").and_then(Value::as_f64), Some(6.0));
    let erg = pair_res.get("ergonomics").unwrap();
    let sp = erg.get("spatialReadability").unwrap();
    assert!(sp.get("exteriorMarginRatio").and_then(Value::as_f64).unwrap_or(0.0) > 0.5);
    let cols = sp.get("legendColumns").and_then(Value::as_arr).unwrap();
    assert!(!cols.is_empty(), "expected exterior legend column detection");

    // 2. Single-file overlay audit
    let ov_res = audit_overlay(&after_bytes, Some("a.jww")).unwrap();
    assert_eq!(ov_res.get("mode").and_then(Value::as_str), Some("overlay"));
    assert!(ov_res.get("overlayEntities").and_then(Value::as_f64).unwrap_or(0.0) >= 6.0);

    // 3. Building IR overlayTarget router never uses 0:5/0:6 on blank sheet & routes cleanly
    let ir_val = ir::build_building_ir(&after_bytes, Some("a.jww")).unwrap();
    let ot = ir_val.get("overlayTarget").unwrap();
    let v_lay = ot.get("ventilationLayer").and_then(Value::as_str).unwrap();
    assert_ne!(v_lay, "0:5");
    assert_ne!(v_lay, "0:6");
}

#[test]
fn e2e_patch_v2_solid_jww_and_jwc_roundtrip() {
    let blank = blank_jww(700, 50.0);
    let solid_op = Obj::new()
        .with("op", "add")
        .with("tempId", Value::Null)
        .with(
            "entity",
            Obj::new()
                .with("kind", "solid")
                .with("layer", "0:D")
                .with(
                    "points",
                    Value::Arr(vec![
                        Value::Arr(vec![1000.0.into(), 1000.0.into()]),
                        Value::Arr(vec![910.0.into(), 975.0.into()]),
                        Value::Arr(vec![910.0.into(), 1025.0.into()]),
                    ]),
                )
                .with(
                    "pen",
                    Obj::new()
                        .with("color", 2)
                        .with("style", 1)
                        .with("width", Value::Null),
                ),
        )
        .into();

    let (jww_bytes, cnt) = apply_ops_bytes(&blank, &[solid_op], "add solid triangle").unwrap();
    assert_eq!(cnt, 1);
    let dec = sen_codec::decode(&jww_bytes, None).unwrap();
    assert_eq!(dec.entities.len(), 1);
    assert_eq!(dec.entities[0].cls(), sen_codec::record::Cls::Solid);

    // Export to .jwc converts solid boundary edges deterministically without panic
    let jwc_bytes = sen_codec::jwc::encode_jww_for_target(&jww_bytes, "out_solid.jwc").unwrap();
    assert!(jwc_bytes.starts_with(b"jw_cad(c)data"));
    let dec_jwc = sen_codec::jwc::normalize_to_jww_cow(&jwc_bytes).unwrap();
    assert!(sen_codec::count_entities(&dec_jwc).unwrap() >= 3);
}

#[test]
fn e2e_expert_compose_vague_korean_prompt_and_auto_gates() {
    use sen_engine::expert::compose_file;

    let dir = std::env::temp_dir().join("sen_expert_compose_e2e");
    let _ = std::fs::remove_dir_all(&dir);
    std::fs::create_dir_all(&dir).unwrap();

    let src = dir.join("house_plan.jww");
    std::fs::write(&src, make_two_room_plan_jww()).unwrap();

    // 1. Rough/vague Korean prompt + auto completion
    let out1 = dir.join("composed_ko.jww");
    let svg1 = dir.join("composed_ko.svg");
    let req1 = Obj::new()
        .with("prompt", "거실 창가에 바닥가라리 2개 화장실 배기팬 현관 리탄 환기계획도 그려줘")
        .into();
    let rep1 = compose_file(src.to_str().unwrap(), out1.to_str().unwrap(), &req1, Some(svg1.to_str().unwrap())).unwrap();
    assert_eq!(rep1.get("schema").and_then(Value::as_str), Some("sen-compose/1"));
    assert_eq!(rep1.get("autoCompleted"), Some(&Value::Bool(true)));
    let aud1 = rep1.get("audit").unwrap();
    assert_eq!(aud1.get("passed"), Some(&Value::Bool(true)), "audit1 failed: {aud1:?}");
    assert_eq!(aud1.get("leaderCrossingCount").and_then(Value::as_f64), Some(0.0));
    assert_eq!(aud1.get("doorSwingInterferenceCount").and_then(Value::as_f64), Some(0.0));
    assert_eq!(aud1.get("coreLayerUntouched"), Some(&Value::Bool(true)));
    assert!(aud1.get("leaderOrtho45Pct").and_then(Value::as_f64).unwrap_or(0.0) >= 85.0);
    assert!(svg1.exists() && std::fs::read_to_string(&svg1).unwrap().contains("<svg"));

    // Multi-head branched callout grouping check + native CDataSolid arrowheads written
    let groups1 = rep1.get("calloutGroups").and_then(Value::as_arr).unwrap();
    assert!(
        groups1.iter().any(|g| g.get("anchorCount").and_then(Value::as_f64).unwrap_or(0.0) >= 2.0),
        "expected multi-head callout group with >= 2 anchors: {groups1:?}"
    );
    let out_bytes = std::fs::read(&out1).unwrap();
    let dec = sen_codec::decode(&out_bytes, None).unwrap();
    assert!(
        dec.entities.iter().any(|e| e.cls() == sen_codec::record::Cls::Solid),
        "expected native CDataSolid arrowheads in composed output"
    );

    // 2. CLI `sen compose` + zero-prompt pure auto mode
    let out2 = dir.join("composed_cli.jww");
    let exe = env!("CARGO_BIN_EXE_sen");
    let cp = std::process::Command::new(exe)
        .args(["compose", src.to_str().unwrap(), "--out", out2.to_str().unwrap(), "--builder", "hoei"])
        .output()
        .unwrap();
    assert!(cp.status.success(), "CLI sen compose failed: {}", String::from_utf8_lossy(&cp.stderr));
    let cli_json = sen_core::json::parse(&String::from_utf8_lossy(&cp.stdout)).unwrap();
    assert_eq!(cli_json.get("builderStyle").and_then(Value::as_str), Some("豊栄建設"));
    assert_eq!(cli_json.get("audit").and_then(|a| a.get("passed")), Some(&Value::Bool(true)));

    // 3. MCP `sen_compose` tool invocation
    let out3 = dir.join("composed_mcp.jww");
    let mcp_req = format!(
        "{}\n{}\n",
        Value::from(
            Obj::new()
                .with("jsonrpc", "2.0")
                .with("id", 1)
                .with("method", "initialize")
                .with("params", Obj::new()),
        )
        .stringify(),
        Value::from(
            Obj::new()
                .with("jsonrpc", "2.0")
                .with("id", 2)
                .with("method", "tools/call")
                .with(
                    "params",
                    Obj::new()
                        .with("name", "sen_compose")
                        .with(
                            "arguments",
                            Obj::new()
                                .with("file", src.to_str().unwrap())
                                .with("out", out3.to_str().unwrap())
                                .with("prompt", "LDK 床ガラリ 2箇所"),
                        ),
                ),
        )
        .stringify()
    );
    let mut child = std::process::Command::new(exe)
        .arg("mcp")
        .stdin(std::process::Stdio::piped())
        .stdout(std::process::Stdio::piped())
        .spawn()
        .unwrap();
    use std::io::Write;
    child.stdin.take().unwrap().write_all(mcp_req.as_bytes()).unwrap();
    let mcp_out = child.wait_with_output().unwrap();
    assert!(mcp_out.status.success());
    let mcp_txt = String::from_utf8_lossy(&mcp_out.stdout);
    assert!(mcp_txt.contains("sen-compose/1") && out3.exists(), "MCP output: {mcp_txt}");

    let _ = std::fs::remove_dir_all(&dir);
}

#[test]
fn e2e_diff_grammar_extraction() {
    use sen_understand::diff::diff_pair;
    let before = make_two_room_plan_jww();
    // Draw a slotted grille + solid arrowhead on 0:D
    let after_ops = vec![
        line_op("0:D", [1000.0, 500.0], [1800.0, 500.0]),
        line_op("0:D", [1800.0, 500.0], [1800.0, 665.0]),
        line_op("0:D", [1800.0, 665.0], [1000.0, 665.0]),
        line_op("0:D", [1000.0, 665.0], [1000.0, 500.0]),
        line_op("0:D", [1200.0, 520.0], [1200.0, 645.0]),
        line_op("0:D", [1400.0, 520.0], [1400.0, 645.0]),
        line_op("0:D", [1600.0, 520.0], [1600.0, 645.0]),
        Obj::new()
            .with("op", "add")
            .with("tempId", Value::Null)
            .with(
                "entity",
                Obj::new()
                    .with("kind", "solid")
                    .with("layer", "0:D")
                    .with(
                        "points",
                        Value::Arr(vec![
                            Value::Arr(vec![1400.0.into(), 580.0.into()]),
                            Value::Arr(vec![1480.0.into(), 605.0.into()]),
                            Value::Arr(vec![1480.0.into(), 555.0.into()]),
                        ]),
                    )
                    .with("pen", Obj::new().with("color", 2).with("style", 1).with("width", Value::Null)),
            )
            .into(),
        text_op("0:D", [9000.0, 580.0], "床ガラリ：W165*L807"),
    ];
    let (after, _) = apply_ops_bytes(&before, &after_ops, "grammar motif test").unwrap();
    let res = diff_pair(&before, &after, Some("b.jww"), Some("a.jww")).unwrap();
    let gr = res.get("ergonomics").and_then(|e| e.get("grammar")).unwrap();
    assert!(
        gr.get("symbolMotifs").and_then(|m| m.get("slottedGrilles")).and_then(Value::as_f64).unwrap_or(0.0) >= 1.0,
        "expected >=1 slottedGrille motif in grammar: {gr:?}"
    );
    assert_eq!(
        gr.get("solidArrowheads").and_then(|s| s.get("count")).and_then(Value::as_f64),
        Some(1.0)
    );
}

#[test]
fn e2e_on_paper_vs_off_paper_plan_separation_and_room_filter() {
    let blank = blank_jww(700, 50.0);
    let mut ops = vec![
        // A3 sheet frame on group 1 (scale=1.0 -> paper mm directly: 420x297)
        //Wait: blank_jww uses header scale=50 across groups; put paper frame via lines on 0:1 won't trigger 1:1 sheet,
        // wait let's check view::views: scaled group (>1.0) beside unscaled? No, flat.paper comes from paper_size() if present,
        // or let's build entities inside A3 (model mm +-10500, +-7425) AND a stacked off-paper copy at y=[14000..18000]
        // Connected box 1 (on-paper 1F plan: 0..6000 x 0..3600)
        line_op("0:1", [0.0, 0.0], [6000.0, 0.0]),
        line_op("0:1", [6000.0, 0.0], [6000.0, 3600.0]),
        line_op("0:1", [6000.0, 3600.0], [0.0, 3600.0]),
        line_op("0:1", [0.0, 3600.0], [0.0, 0.0]),
        line_op("0:1", [120.0, 120.0], [5880.0, 120.0]),
        line_op("0:1", [5880.0, 120.0], [5880.0, 3480.0]),
        line_op("0:1", [5880.0, 3480.0], [120.0, 3480.0]),
        line_op("0:1", [120.0, 3480.0], [120.0, 120.0]),
        text_op("0:6", [1500.0, 1800.0], "LDK"),
        // Non-room construction notes that MUST be filtered by is_room_name
        text_op("0:6", [2000.0, 1200.0], "ホールダウン"),
        text_op("0:6", [2400.0, 1400.0], "キッチンパネル範囲"),
        text_op("0:6", [1000.0, -500.0], "1階平面図"),
    ];
    // Add off-paper stacked revision copy at y = 14000..17600 with "基礎伏図"
    for &(ax, ay, bx, by) in &[
        (0.0, 14000.0, 6000.0, 14000.0),
        (6000.0, 14000.0, 6000.0, 17600.0),
        (6000.0, 17600.0, 0.0, 17600.0),
        (0.0, 17600.0, 0.0, 14000.0),
        (120.0, 14120.0, 5880.0, 14120.0),
        (5880.0, 14120.0, 5880.0, 17480.0),
        (5880.0, 17480.0, 120.0, 17480.0),
        (120.0, 17480.0, 120.0, 14120.0),
    ] {
        ops.push(line_op("0:1", [ax, ay], [bx, by]));
    }
    ops.push(text_op("0:6", [1500.0, 15500.0], "玄関"));
    ops.push(text_op("0:6", [1500.0, 13400.0], "基礎伏図"));
    // Even add a couple cross-lines in the gap on a second group 2:0 to ensure views() keeps them separate
    ops.push(line_op("2:0", [100.0, 100.0], [5900.0, 100.0]));
    ops.push(line_op("2:0", [5900.0, 100.0], [5900.0, 3500.0]));

    let (bytes, _) = apply_ops_bytes(&blank, &ops, "on-paper vs off-paper test").unwrap();
    let ir_val = ir::build_building_ir(&bytes, Some("02.1階平面図.jww")).unwrap();
    let stories = ir_val
        .get("assembly")
        .and_then(|a| a.get("stories"))
        .and_then(Value::as_arr)
        .unwrap();
    // On-paper 1F view must be classified as 1F (never FND) and deduplicated cleanly
    let one_f = stories.iter().find(|s| s.get("id").and_then(Value::as_str) == Some("1F"));
    assert!(one_f.is_some(), "expected clean 1F story: {stories:?}");
    let one_f_cnt = stories.iter().filter(|s| s.get("id").and_then(Value::as_str) == Some("1F")).count();
    assert_eq!(one_f_cnt, 1, "must deduplicate same-(sourceFile, storyId) views: {stories:?}");

    let rooms = one_f.unwrap().get("rooms").and_then(Value::as_arr).unwrap();
    let names: Vec<&str> = rooms
        .iter()
        .flat_map(|r| r.get("names").and_then(Value::as_arr).into_iter().flatten())
        .filter_map(Value::as_str)
        .collect();
    assert!(names.contains(&"LDK"), "expected LDK in 1F rooms: {names:?}");
    assert!(!names.contains(&"ホールダウン"), "ホールダウン must not be parsed as room: {names:?}");
    assert!(!names.contains(&"キッチンパネル範囲"), "キッチンパネル範囲 must not be parsed as room: {names:?}");
}
