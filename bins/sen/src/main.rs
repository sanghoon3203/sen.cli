mod commands;
mod mcp;

use sen_core::timing;
use std::io::Write;

fn main() {
    timing::start();
    let argv: Vec<String> = std::env::args().skip(1).collect();
    let code = match commands::main_argv(&argv) {
        Ok(v) => {
            let _ = writeln!(std::io::stdout().lock(), "{}", v.stringify());
            0
        }
        Err(e) => {
            let _ = writeln!(std::io::stdout().lock(), "{}", commands::error_json(&e).stringify());
            1
        }
    };
    timing::finish();
    std::process::exit(code);
}
