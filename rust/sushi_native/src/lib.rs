//! Python bindings for `src/sushi/native_core.py`: generated from the signatures in `port.rs` by rust-anything.
//! Regenerate with `rust-anything refresh` after changing them.

#![allow(clippy::too_many_arguments)]
// Without the module (a front door links the crate as a plain library) nothing calls these.
#![cfg_attr(not(feature = "python-module"), allow(dead_code, unused_imports))]

use pyo3::prelude::*;

pub mod audio_dsp;
pub mod honeytoken;
pub mod hud_overlay;
pub mod input_guard;
pub mod js;
pub mod pill_uia;
pub mod port;
pub mod screen_streamer;
pub mod som_compositor;
pub mod uia_actions;
pub mod uia_tree;

/// mimalloc: faster than the system allocator per call, and batches on all cores do not
/// serialize on it.
#[cfg(feature = "global-allocator")]
#[global_allocator]
static GLOBAL: mimalloc::MiMalloc = mimalloc::MiMalloc;

pub mod pyconv;
pub mod pynum;

#[allow(unused_imports)]
use pynum::Num;

/// The subclass that prints the message, made once per original class and kept, so every raise
/// of the class gives the same type. It pickles through `_unpickled_error`, since pickle looks the
/// name up and finds the original.
fn printing<'py>(
    py: Python<'py>,
    class: &Bound<'py, pyo3::types::PyType>,
) -> Option<Bound<'py, pyo3::types::PyType>> {
    static MADE: pyo3::sync::PyOnceLock<Py<pyo3::types::PyDict>> = pyo3::sync::PyOnceLock::new();
    let made = MADE
        .get_or_init(py, || pyo3::types::PyDict::new(py).unbind())
        .bind(py);
    if let Ok(Some(found)) = made.get_item(class) {
        return found.cast_into().ok();
    }
    let attrs = pyo3::types::PyDict::new(py);
    for key in ["__module__", "__qualname__", "__doc__"] {
        attrs.set_item(key, class.getattr(key).ok()?).ok()?;
    }
    // A bypassed initializer may leave the original __str__ without
    // fields it needs. Keep the recorded rendering independent of args.
    let globals = pyo3::types::PyDict::new(py);
    globals.set_item("native", NATIVE.get(py)?.bind(py)).ok()?;
    py.run(
        cr"
def render(self):
    state = BaseException.__dict__['__dict__'].__get__(self)
    if '_rust_anything_message' in state:
        return state['_rust_anything_message']
    return BaseException.__str__(self)

def reduce(self):
    state = BaseException.__dict__['__dict__'].__get__(self)
    if '_rust_anything_payload' in state:
        return (native._replay_error, (state['_rust_anything_payload'],), state)
    kind = f'{type(self).__module__}.{type(self).__name__}'
    return (native._unpickled_error, (kind, str(self)), state)
",
        Some(&globals),
        None,
    )
    .ok()?;
    attrs
        .set_item("__str__", globals.get_item("render").ok()??)
        .ok()?;
    attrs
        .set_item("__reduce__", globals.get_item("reduce").ok()??)
        .ok()?;
    let built = py
        .import("builtins")
        .ok()?
        .getattr("type")
        .ok()?
        .call1((class.name().ok()?, (class,), attrs))
        .ok()?;
    let kept = made
        .call_method1("setdefault", (class, &built))
        .unwrap_or(built);
    kept.cast_into().ok()
}

/// A `$error` message: `{"$error": {"type": "...", "message": ..., "args": [...]}}`. The
/// message is plain text or the lone-surrogate markers (`$utf16`, `$codepoints`), and `args`,
/// when recorded, are the original exception's constructor arguments, so the port raises the
/// class exactly as the original did (`ValueError("negative", -2)`, not one string).
fn encoded_error(message: &str) -> Option<PyErr> {
    let value: serde_json::Value = serde_json::from_str(message).ok()?;
    let error = value.get("$error")?;
    let kind = error.get("type")?.as_str()?;
    let encoded = error.get("message")?;
    let recorded_args = error.get("args").filter(|args| args.is_array());
    Python::attach(|py| {
        use pyo3::types::{PyList, PyString, PyType};

        const ORIGINAL_PACKAGES: &[&str] = &["sushi"];
        let builtins = py.import("builtins").ok()?;
        let text = pyconv::to_py(py, encoded)
            .ok()?
            .into_bound(py)
            .cast_into::<PyString>()
            .ok()?;
        let class = match kind.rsplit_once('.') {
            Some((module, name)) => {
                let loaded = py.import("sys").ok()?.getattr("modules").ok()?;
                let top = module.split('.').next().unwrap_or(module);
                let target = match loaded.get_item(module) {
                    Ok(module) => module,
                    Err(_) if ORIGINAL_PACKAGES.contains(&top) => {
                        py.import(module).ok()?.into_any()
                    }
                    Err(_) => return None,
                };
                target.getattr(name).ok()?.cast_into::<PyType>().ok()?
            }
            // The recorder qualifies every non-builtin class, even if the
            // source module also defines a TypeError or KeyError.
            None => builtins.getattr(kind).ok()?.cast_into::<PyType>().ok()?,
        };
        if !class
            .is_subclass_of::<pyo3::exceptions::PyException>()
            .ok()?
        {
            return None;
        }
        let value = if let Some(args) = recorded_args {
            let list = PyList::empty(py);
            for argument in args.as_array()? {
                list.append(pyconv::to_py(py, argument).ok()?).ok()?;
            }
            let tuple = pyo3::types::PyTuple::new(py, list.iter()).ok()?;
            // BaseException.args can contain *more* than __init__ accepts.
            // Preserve normal construction (including any extra fields) when
            // possible, else allocate the original class without its initializer.
            let value = match class.call1(&tuple) {
                Ok(value) if value.get_type().is(&class) => value,
                _ => {
                    let base = builtins.getattr("BaseException").ok()?;
                    let needs_text = !class
                        .getattr("__str__")
                        .ok()?
                        .is(&base.getattr("__str__").ok()?);
                    let target = if needs_text {
                        printing(py, &class)?
                    } else {
                        class.clone()
                    };
                    let value = base
                        .call_method1("__new__", (&target,))
                        .or_else(|_| target.call_method1("__new__", (&target,)))
                        .ok()?;
                    if !value.get_type().is(&target) {
                        return None;
                    }
                    if needs_text {
                        let state = base
                            .getattr("__dict__")
                            .ok()?
                            .get_item("__dict__")
                            .ok()?
                            .call_method1("__get__", (&value,))
                            .ok()?;
                        state.set_item("_rust_anything_message", &text).ok()?;
                        state.set_item("_rust_anything_payload", message).ok()?;
                    }
                    value
                }
            };
            builtins
                .getattr("BaseException")
                .ok()?
                .getattr("args")
                .ok()?
                .call_method1("__set__", (&value, &tuple))
                .ok()?;
            if value.is_instance_of::<pyo3::exceptions::PyOSError>() {
                for key in ["filename", "filename2", "winerror"] {
                    if let Some(v) = error.get(key) {
                        // Resolve the actual field without running getters or
                        // __setattr__. A subclass may override a slot with a property.
                        let lookup = py.import("inspect").ok()?.getattr("getattr_static").ok()?;
                        let field = lookup.call1((value.get_type(), key, py.None())).ok()?;
                        let setter = lookup
                            .call1((field.get_type(), "__set__", py.None()))
                            .ok()?;
                        let restored = pyconv::to_py(py, v).ok()?;
                        if setter.is_none() {
                            // On Unix, winerror can be an ordinary instance attribute.
                            builtins
                                .getattr("BaseException")
                                .ok()?
                                .getattr("__dict__")
                                .ok()?
                                .get_item("__dict__")
                                .ok()?
                                .call_method1("__get__", (&value,))
                                .ok()?
                                .set_item(key, restored)
                                .ok()?;
                        } else {
                            setter.call1((&field, &value, restored)).ok()?;
                        }
                    }
                }
            }
            value
        } else if class.is(&builtins.getattr("KeyError").ok()?) {
            let key = py
                .import("ast")
                .ok()?
                .call_method1("literal_eval", (&text,))
                .ok()?;
            class.call1((key,)).ok()?
        } else {
            match class.call1((&text,)) {
                Ok(value) if value.is_instance(&class).ok()? => value,
                _ => {
                    let value = class.call_method1("__new__", (&class, &text)).ok()?;
                    if !value.is_instance(&class).ok()? {
                        return None;
                    }
                    builtins
                        .getattr("BaseException")
                        .ok()?
                        .getattr("args")
                        .ok()?
                        .call_method1("__set__", (&value, (&text,)))
                        .ok()?;
                    value
                }
            }
        };
        Some(PyErr::from_value(value))
    })
}

fn error(message: String) -> PyErr {
    if let Some(error) = encoded_error(&message) {
        return error;
    }
    use pyo3::exceptions as e;
    const ORIGINAL_PACKAGES: &[&str] = &["sushi"];
    /// The class made without running its `__init__`, for a constructor that takes other arguments
    /// than the message (or none): `__new__` keeps the message as the exception's `args`. A class
    /// whose own `__str__` reads what its `__init__` would have set is raised through a subclass of
    /// the same name and module that prints the message, so `except` on the class still catches it.
    fn without_init<'py>(
        py: Python<'py>,
        class: &Bound<'py, pyo3::types::PyType>,
        text: &str,
    ) -> Option<Bound<'py, PyAny>> {
        let builtins = py.import("builtins").ok()?;
        let base_str = builtins
            .getattr("BaseException")
            .ok()?
            .getattr("__str__")
            .ok()?;
        let target = if class.getattr("__str__").ok()?.is(&base_str) {
            class.clone()
        } else {
            printing(py, class)?
        };
        let value = target.call_method1("__new__", (&target, text)).ok()?;
        // A `__new__` of the class's own may hand back another object: leave that one alone.
        if !value.is_instance(class).ok()? {
            return None;
        }
        // It may also drop its arguments: the message goes in `args` either way, through
        // `BaseException.args` itself, since the class may override `__setattr__`.
        builtins
            .getattr("BaseException")
            .ok()?
            .getattr("args")
            .ok()?
            .call_method1("__set__", (&value, (text,)))
            .ok()?;
        Some(value)
    }
    /// `Err("Kind: text")` for a `Kind` the match below does not know: a built-in exception's name or
    /// `package.module.Class`, called with the text, or made without its `__init__` when that takes
    /// other arguments. None when it names no `Exception` subclass or no instance can be made.
    fn named_error(kind: &str, text: &str) -> Option<PyErr> {
        Python::attach(|py| {
            // Each dotted part must be a Python identifier, by Python's own rules (`str.isidentifier`).
            let identifier = |part: &str| {
                pyo3::types::PyString::new(py, part)
                    .call_method0("isidentifier")
                    .and_then(|ok| ok.extract::<bool>())
                    .unwrap_or(false)
            };
            if !kind.split('.').all(identifier) {
                return None;
            }
            let (module, name) = kind.rsplit_once('.').unwrap_or(("builtins", kind));
            let target_mod = if module == "builtins" {
                py.import("builtins").ok()?.into_any()
            } else {
                let sys_modules = py.import("sys").ok()?.getattr("modules").ok()?;
                let top = module.split('.').next().unwrap_or(module);
                match sys_modules.get_item(module) {
                    Ok(loaded) => loaded,
                    Err(_) if ORIGINAL_PACKAGES.contains(&top) => {
                        py.import(module).ok()?.into_any()
                    }
                    Err(_) => return None,
                }
            };
            let class = target_mod.getattr(name).ok()?;
            let class = class.cast_into::<pyo3::types::PyType>().ok()?;
            if !class
                .is_subclass_of::<pyo3::exceptions::PyException>()
                .ok()?
            {
                return None;
            }
            let value = match class.call1((text,)) {
                Ok(value) if value.is_instance(&class).ok()? => value,
                _ => without_init(py, &class, text)?,
            };
            Some(PyErr::from_value(value))
        })
    }
    let (kind, text) = message.split_once(": ").unwrap_or(("", message.as_str()));
    let text = text.to_string();
    match kind {
        "TypeError" => e::PyTypeError::new_err(text),
        "KeyError" => key_error(text),
        "IndexError" => e::PyIndexError::new_err(text),
        "OverflowError" => e::PyOverflowError::new_err(text),
        "ZeroDivisionError" => e::PyZeroDivisionError::new_err(text),
        "AttributeError" => e::PyAttributeError::new_err(text),
        "RuntimeError" => e::PyRuntimeError::new_err(text),
        "NotImplementedError" => e::PyNotImplementedError::new_err(text),
        "LookupError" => e::PyLookupError::new_err(text),
        "ArithmeticError" => e::PyArithmeticError::new_err(text),
        "UnicodeError" => e::PyUnicodeError::new_err(text),
        "ValueError" => e::PyValueError::new_err(text),
        _ => named_error(kind, &text).unwrap_or_else(|| e::PyValueError::new_err(message)),
    }
}

fn key_error(text: String) -> PyErr {
    if text.is_empty() {
        return pyo3::exceptions::PyKeyError::new_err(());
    }
    let key = Python::attach(|py| {
        let literal = py
            .import("ast")
            .ok()?
            .call_method1("literal_eval", (&text,))
            .ok()
            .filter(|key| {
                key.repr()
                    .and_then(|r| r.extract::<String>())
                    .is_ok_and(|r| r == text)
            });
        if let Some(key) = literal {
            return Some(key.unbind());
        }
        static PRINTED: pyo3::sync::PyOnceLock<Option<Py<PyAny>>> = pyo3::sync::PyOnceLock::new();
        let printed = PRINTED.get_or_init(py, || {
            let globals = pyo3::types::PyDict::new(py);
            py.run(
                cr"
class KeyText(str):
    __slots__ = ()
    def __repr__(self):
        return str.__str__(self)
    def __reduce__(self):
        return (str, (str.__str__(self),))
",
                Some(&globals),
                None,
            )
            .ok()?;
            Some(globals.get_item("KeyText").ok()??.unbind())
        });
        Some(printed.as_ref()?.bind(py).call1((&text,)).ok()?.unbind())
    });
    match key {
        Some(key) => pyo3::exceptions::PyKeyError::new_err((key,)),
        None => pyo3::exceptions::PyKeyError::new_err(text),
    }
}

/// Batch verification needs the exception the scalar binding actually raises.
#[pyfunction]
#[pyo3(name = "_replay_error")]
fn replay_error(py: Python<'_>, payload: String) -> Py<PyAny> {
    error(payload).into_value(py).into_any()
}

/// The native module, kept so `error()` can name `_unpickled_error` for pickle.
static NATIVE: pyo3::sync::PyOnceLock<Py<PyModule>> = pyo3::sync::PyOnceLock::new();

/// What unpickling (or copying) an error of an original class calls: the error `error()` raises
/// for `kind: text`.
#[pyfunction]
#[pyo3(name = "_unpickled_error")]
fn unpickled_error(py: Python<'_>, kind: &str, text: &str) -> Py<PyAny> {
    error(format!("{kind}: {text}"))
        .value(py)
        .clone()
        .into_any()
        .unbind()
}

mod py_str {
    use pyo3::prelude::*;
    use pyo3::types::PyString;

    fn lone(obj: &Bound<'_, PyAny>) -> bool {
        obj.is_instance_of::<PyString>() && obj.extract::<String>().is_err()
    }

    fn refused(name: &str) -> PyErr {
        pyo3::exceptions::PyTypeError::new_err(format!(
            "argument '{name}': str holds a lone surrogate, which a Rust String cannot hold"
        ))
    }

    #[allow(dead_code)]
    fn one(obj: &Bound<'_, PyAny>, name: &str) -> PyResult<String> {
        obj.extract::<String>()
            .map_err(|e| if lone(obj) { refused(name) } else { e })
    }

    #[allow(dead_code)]
    fn optional(obj: &Bound<'_, PyAny>, name: &str) -> PyResult<Option<String>> {
        if obj.is_none() {
            Ok(None)
        } else {
            one(obj, name).map(Some)
        }
    }

    #[allow(dead_code)]
    fn list(obj: &Bound<'_, PyAny>, name: &str) -> PyResult<Vec<String>> {
        obj.extract::<Vec<String>>().map_err(|e| {
            let holds_lone = !obj.is_instance_of::<PyString>()
                && obj
                    .try_iter()
                    .is_ok_and(|items| items.flatten().any(|x| lone(&x)));
            if holds_lone { refused(name) } else { e }
        })
    }

    pub fn list_tokens(obj: &Bound<'_, PyAny>) -> PyResult<Vec<String>> {
        list(obj, "tokens")
    }

    pub fn one_text(obj: &Bound<'_, PyAny>) -> PyResult<String> {
        one(obj, "text")
    }
}

fn is_injected_keyboard_flags_inner(flags: i64) -> Result<bool, String> {
    let out = port::is_injected_keyboard_flags(flags)?;
    Ok(out)
}

/// `is_injected_keyboard_flags`.
#[pyfunction]
#[pyo3(name = "is_injected_keyboard_flags", signature = (flags))]
fn is_injected_keyboard_flags_py(flags: i64) -> PyResult<bool> {
    is_injected_keyboard_flags_inner(flags).map_err(crate::error)
}

fn is_injected_mouse_flags_inner(flags: i64) -> Result<bool, String> {
    let out = port::is_injected_mouse_flags(flags)?;
    Ok(out)
}

/// `is_injected_mouse_flags`.
#[pyfunction]
#[pyo3(name = "is_injected_mouse_flags", signature = (flags))]
fn is_injected_mouse_flags_py(flags: i64) -> PyResult<bool> {
    is_injected_mouse_flags_inner(flags).map_err(crate::error)
}

fn classify_ll_keyboard_event_inner(
    vk_code: i64,
    flags: i64,
    wparam: i64,
    monitoring_active: bool,
    already_triggered: bool,
) -> Result<Option<String>, String> {
    let out = port::classify_ll_keyboard_event(
        vk_code,
        flags,
        wparam,
        monitoring_active,
        already_triggered,
    )?;
    Ok(out)
}

/// `classify_ll_keyboard_event`.
#[pyfunction]
#[pyo3(name = "classify_ll_keyboard_event", signature = (vk_code, flags, wparam, monitoring_active, already_triggered))]
fn classify_ll_keyboard_event_py(
    vk_code: i64,
    flags: i64,
    wparam: i64,
    monitoring_active: bool,
    already_triggered: bool,
) -> PyResult<Option<String>> {
    classify_ll_keyboard_event_inner(vk_code, flags, wparam, monitoring_active, already_triggered)
        .map_err(crate::error)
}

fn classify_ll_mouse_event_inner(
    x: i64,
    y: i64,
    flags: i64,
    wparam: i64,
    expected_x: i64,
    expected_y: i64,
    deadzone_px: f64,
    monitoring_active: bool,
    already_triggered: bool,
) -> Result<Vec<f64>, String> {
    let out = port::classify_ll_mouse_event(
        x,
        y,
        flags,
        wparam,
        expected_x,
        expected_y,
        deadzone_px,
        monitoring_active,
        already_triggered,
    )?;
    Ok(out)
}

/// `classify_ll_mouse_event`.
#[pyfunction]
#[pyo3(name = "classify_ll_mouse_event", signature = (x, y, flags, wparam, expected_x, expected_y, deadzone_px, monitoring_active, already_triggered))]
fn classify_ll_mouse_event_py(
    x: i64,
    y: i64,
    flags: i64,
    wparam: i64,
    expected_x: i64,
    expected_y: i64,
    deadzone_px: f64,
    monitoring_active: bool,
    already_triggered: bool,
) -> PyResult<Vec<f64>> {
    classify_ll_mouse_event_inner(
        x,
        y,
        flags,
        wparam,
        expected_x,
        expected_y,
        deadzone_px,
        monitoring_active,
        already_triggered,
    )
    .map_err(crate::error)
}

fn resample_mono_i16_bytes_inner(
    pcm_bytes: Bound<'_, PyAny>,
    channels: i64,
    src_rate: i64,
    dst_rate: i64,
    out_len: i64,
) -> Result<Vec<u8>, String> {
    let pcm_bytes: Vec<u8> = crate::pyconv::FromPy::from_py(&pcm_bytes)?;
    let out = port::resample_mono_i16_bytes(pcm_bytes, channels, src_rate, dst_rate, out_len)?;
    Ok(out)
}

/// `resample_mono_i16_bytes`.
#[pyfunction]
#[pyo3(name = "resample_mono_i16_bytes", signature = (pcm_bytes, channels, src_rate, dst_rate, out_len))]
fn resample_mono_i16_bytes_py(
    py: Python<'_>,
    pcm_bytes: Bound<'_, PyAny>,
    channels: i64,
    src_rate: i64,
    dst_rate: i64,
    out_len: i64,
) -> PyResult<Py<PyAny>> {
    resample_mono_i16_bytes_inner(pcm_bytes, channels, src_rate, dst_rate, out_len)
        .map_err(crate::error)
        .and_then(|v| crate::pyconv::ToPy::into_py(v, py))
}

fn scan_honeytokens_plain_inner(tokens: Vec<String>, text: String) -> Result<Vec<i64>, String> {
    let out = port::scan_honeytokens_plain(tokens, text)?;
    Ok(out)
}

/// `scan_honeytokens_plain`.
#[pyfunction]
#[pyo3(name = "scan_honeytokens_plain", signature = (tokens, text))]
fn scan_honeytokens_plain_py(
    #[pyo3(from_py_with = crate::py_str::list_tokens)] tokens: Vec<String>,
    #[pyo3(from_py_with = crate::py_str::one_text)] text: String,
) -> PyResult<Vec<i64>> {
    scan_honeytokens_plain_inner(tokens, text).map_err(crate::error)
}

fn compute_block_stats_i16_bytes_inner(pcm_bytes: Bound<'_, PyAny>) -> Result<Vec<f64>, String> {
    let pcm_bytes: Vec<u8> = crate::pyconv::FromPy::from_py(&pcm_bytes)?;
    let out = port::compute_block_stats_i16_bytes(pcm_bytes)?;
    Ok(out)
}

/// `compute_block_stats_i16_bytes`.
#[pyfunction]
#[pyo3(name = "compute_block_stats_i16_bytes", signature = (pcm_bytes))]
fn compute_block_stats_i16_bytes_py(pcm_bytes: Bound<'_, PyAny>) -> PyResult<Vec<f64>> {
    compute_block_stats_i16_bytes_inner(pcm_bytes).map_err(crate::error)
}

fn double_clap_detect_i16_bytes_inner(
    pcm_bytes: Bound<'_, PyAny>,
    sample_rate: i64,
    peak_min: f64,
    rms_ratio: f64,
    max_duration_ms: f64,
    min_gap_ms: f64,
    max_gap_ms: f64,
    cooldown_s: f64,
) -> Result<Vec<Vec<f64>>, String> {
    let pcm_bytes: Vec<u8> = crate::pyconv::FromPy::from_py(&pcm_bytes)?;
    let out = port::double_clap_detect_i16_bytes(
        pcm_bytes,
        sample_rate,
        peak_min,
        rms_ratio,
        max_duration_ms,
        min_gap_ms,
        max_gap_ms,
        cooldown_s,
    )?;
    Ok(out)
}

/// `double_clap_detect_i16_bytes`.
#[pyfunction]
#[pyo3(name = "double_clap_detect_i16_bytes", signature = (pcm_bytes, sample_rate, peak_min, rms_ratio, max_duration_ms, min_gap_ms, max_gap_ms, cooldown_s))]
fn double_clap_detect_i16_bytes_py(
    py: Python<'_>,
    pcm_bytes: Bound<'_, PyAny>,
    sample_rate: i64,
    peak_min: f64,
    rms_ratio: f64,
    max_duration_ms: f64,
    min_gap_ms: f64,
    max_gap_ms: f64,
    cooldown_s: f64,
) -> PyResult<Py<PyAny>> {
    double_clap_detect_i16_bytes_inner(
        pcm_bytes,
        sample_rate,
        peak_min,
        rms_ratio,
        max_duration_ms,
        min_gap_ms,
        max_gap_ms,
        cooldown_s,
    )
    .map_err(crate::error)
    .and_then(|v| crate::pyconv::ToPy::into_py(v, py))
}

fn compute_tile_block_hash_bgra_inner(
    bgra: Bound<'_, PyAny>,
    width: i64,
    height: i64,
) -> Result<Vec<u8>, String> {
    let bgra: Vec<u8> = crate::pyconv::FromPy::from_py(&bgra)?;
    port::compute_tile_block_hash_bgra(bgra, width, height)
}

/// `compute_tile_block_hash_bgra`.
#[pyfunction]
#[pyo3(name = "compute_tile_block_hash_bgra", signature = (bgra, width, height))]
fn compute_tile_block_hash_bgra_py(
    py: Python<'_>,
    bgra: Bound<'_, PyAny>,
    width: i64,
    height: i64,
) -> PyResult<Py<PyAny>> {
    compute_tile_block_hash_bgra_inner(bgra, width, height)
        .map_err(crate::error)
        .and_then(|v| crate::pyconv::ToPy::into_py(v, py))
}

fn downscale_bgra_to_rgb_bytes_inner(
    bgra: Bound<'_, PyAny>,
    src_w: i64,
    src_h: i64,
    dst_w: i64,
    dst_h: i64,
) -> Result<Vec<u8>, String> {
    let bgra: Vec<u8> = crate::pyconv::FromPy::from_py(&bgra)?;
    port::downscale_bgra_to_rgb_bytes(bgra, src_w, src_h, dst_w, dst_h)
}

/// `downscale_bgra_to_rgb_bytes`.
#[pyfunction]
#[pyo3(name = "downscale_bgra_to_rgb_bytes", signature = (bgra, src_w, src_h, dst_w, dst_h))]
fn downscale_bgra_to_rgb_bytes_py(
    py: Python<'_>,
    bgra: Bound<'_, PyAny>,
    src_w: i64,
    src_h: i64,
    dst_w: i64,
    dst_h: i64,
) -> PyResult<Py<PyAny>> {
    downscale_bgra_to_rgb_bytes_inner(bgra, src_w, src_h, dst_w, dst_h)
        .map_err(crate::error)
        .and_then(|v| crate::pyconv::ToPy::into_py(v, py))
}

#[cfg(feature = "python-module")]
#[pymodule]
#[pyo3(name = "_native")]
fn native_module(m: &Bound<'_, PyModule>) -> PyResult<()> {
    let _ = crate::NATIVE.set(m.py(), m.clone().unbind());
    m.add_function(wrap_pyfunction!(crate::unpickled_error, m)?)?;
    m.add_function(wrap_pyfunction!(crate::replay_error, m)?)?;
    m.add_function(wrap_pyfunction!(crate::is_injected_keyboard_flags_py, m)?)?;
    m.add_function(wrap_pyfunction!(crate::is_injected_mouse_flags_py, m)?)?;
    m.add_function(wrap_pyfunction!(crate::classify_ll_keyboard_event_py, m)?)?;
    m.add_function(wrap_pyfunction!(crate::classify_ll_mouse_event_py, m)?)?;
    m.add_function(wrap_pyfunction!(crate::resample_mono_i16_bytes_py, m)?)?;
    m.add_function(wrap_pyfunction!(crate::scan_honeytokens_plain_py, m)?)?;
    m.add_function(wrap_pyfunction!(
        crate::compute_block_stats_i16_bytes_py,
        m
    )?)?;
    m.add_function(wrap_pyfunction!(crate::double_clap_detect_i16_bytes_py, m)?)?;
    m.add_function(wrap_pyfunction!(crate::compute_tile_block_hash_bgra_py, m)?)?;
    m.add_function(wrap_pyfunction!(crate::downscale_bgra_to_rgb_bytes_py, m)?)?;
    crate::input_guard::register_submodule(m)?;
    crate::audio_dsp::register_submodule(m)?;
    crate::honeytoken::register_submodule(m)?;
    crate::hud_overlay::register_submodule(m)?;
    crate::pill_uia::register_submodule(m)?;
    crate::screen_streamer::register_submodule(m)?;
    crate::som_compositor::register_submodule(m)?;
    crate::uia_actions::register_submodule(m)?;
    crate::uia_tree::register_submodule(m)?;
    Ok(())
}
