//! WASI stdio plugin template: read args JSON from stdin, write result JSON to stdout.
//!
//! Build: `cargo build --release --target wasm32-wasip1`
//! Copy `target/wasm32-wasip1/release/wasm-plugin-template.wasm` to your
//! plugin directory as `module.wasm`, add a `plugin.json` manifest, then
//! install via the asset library WASM plugins tab (or drop the directory
//! into `APP_HOME/wasm_plugins/`).

use std::io::{self, Read, Write};
use serde_json::{json, Value};

fn main() {
    let mut input = String::new();
    io::stdin().read_to_string(&mut input).expect("read stdin");
    let args: Value = serde_json::from_str(&input).unwrap_or_else(|_| json!({}));

    // Replace this with your plugin logic. Keep it CPU-bound and deterministic;
    // the host enforces fuel, memory and timeout ceilings.
    let result = json!({
        "echo": args,
        "message": "hello from rust wasm"
    });

    let stdout = io::stdout();
    let mut handle = stdout.lock();
    serde_json::to_writer(&mut handle, &result).expect("write stdout");
    handle.flush().expect("flush stdout");
}
