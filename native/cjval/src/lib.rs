//! cjval (the official CityJSON validator) for Blender's Python; see README.md for how the wheel is built.
use std::panic::{catch_unwind, AssertUnwindSafe};

use cjval::CJValidator;
use pyo3::exceptions::PyRuntimeError;
use pyo3::prelude::*;
use serde_json::{json, Map, Value};

const SHOWN: usize = 20; // messages kept per check; the count is always complete

fn note(found: &mut Map<String, Value>, check: String, warning: bool, errors: &[String], line: Option<usize>) {
    if errors.is_empty() {
        return;
    }
    let entry = found
        .entry(check)
        .or_insert_with(|| json!({"warning": warning, "count": 0, "first": []}));
    entry["count"] = json!(entry["count"].as_u64().unwrap_or(0) + errors.len() as u64);
    let first = entry["first"].as_array_mut().unwrap();
    for e in errors.iter().take(SHOWN.saturating_sub(first.len())) {
        first.push(json!(match line {
            Some(n) => format!("line {n}: {e}"),
            None => e.clone(),
        }));
    }
}

fn add(found: &mut Map<String, Value>, v: &CJValidator, line: Option<usize>) {
    for (check, sum) in v.validate() {
        note(found, check, sum.is_warning(), sum.get_errors(), line);
    }
}

fn run(text: &str, seq: bool) -> String {
    let mut found = Map::new();
    if !seq {
        add(&mut found, &CJValidator::from_str(text), None);
        return Value::Object(found).to_string();
    }
    let mut lines = text.lines().enumerate().filter(|(_, l)| !l.trim().is_empty());
    let header = lines.next().map_or("", |(_, l)| l);
    add(&mut found, &CJValidator::from_str(header), Some(1));
    let features: Vec<(usize, &str)> = lines.collect();
    if found.values().any(|e| e["warning"] == false) || features.is_empty() {
        return Value::Object(found).to_string();
    }
    // cjval compiles the schema again for every feature (about 60 ms), so the features are shared out
    let threads = std::thread::available_parallelism().map_or(1, |n| n.get());
    let parts: Vec<Map<String, Value>> = std::thread::scope(|s| {
        let jobs: Vec<_> = features
            .chunks(features.len().div_ceil(threads))
            .map(|chunk| {
                s.spawn(move || {
                    let (mut part, mut v) = (Map::new(), CJValidator::from_str(header));
                    for (i, line) in chunk {
                        match v.from_str_cjfeature(line) {
                            Ok(()) => add(&mut part, &v, Some(i + 1)),
                            Err(e) => note(&mut part, "json_syntax".into(), false, &[e], Some(i + 1)),
                        }
                    }
                    part
                })
            })
            .collect();
        jobs.into_iter().map(|j| j.join().unwrap()).collect()
    });
    for part in parts {
        for (check, e) in part {
            let more: Vec<String> = serde_json::from_value(e["first"].clone()).unwrap();
            let before = found.get(&check).map_or(0, |f| f["count"].as_u64().unwrap());
            note(&mut found, check.clone(), e["warning"] == true, &more, None);
            found[&check]["count"] = json!(before + e["count"].as_u64().unwrap());
        }
    }
    Value::Object(found).to_string()
}

/// check(text, seq) -> JSON text {check: {"warning", "count", "first"}}; "{}" = nothing found.
/// RuntimeError when cjval itself stopped (it panics on some malformed input).
#[pyfunction]
fn check(py: Python<'_>, text: String, seq: bool) -> PyResult<String> {
    py.detach(|| catch_unwind(AssertUnwindSafe(|| run(&text, seq))))
        .map_err(|_| PyRuntimeError::new_err("cjval stopped on this file"))
}

#[pymodule]
fn cgml_cjval(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("__version__", env!("CARGO_PKG_VERSION"))?;
    m.add_function(wrap_pyfunction!(check, m)?)
}
