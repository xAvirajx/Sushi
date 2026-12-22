//! Bounded Windows UI Automation (`IUIAutomation`) tree extractor with hard Rust-side
//! password/credential redaction and dedicated MTA COM worker execution.

use std::collections::HashSet;
use std::sync::{
    Arc, Mutex,
    atomic::{AtomicBool, AtomicIsize, AtomicUsize, Ordering},
    mpsc,
};
use std::thread;
use std::time::{Duration, Instant};

use pyo3::prelude::*;
use pyo3::types::PyDict;

/// Global Single-App Private Mode HWND lock (`0` = unlocked). Shared with `screen_streamer`.
pub static PRIVATE_APP_HWND: AtomicIsize = AtomicIsize::new(0);

pub const DEFAULT_UIA_TIMEOUT_MS: u64 = 150;
pub const DEFAULT_MAX_CONTROLS: usize = 250;
pub const DEFAULT_MAX_DEPTH: usize = 12;
pub const REDACTED_VALUE: &str = "[REDACTED]";
const MAX_ORPHAN_UIA_WORKERS: usize = 4;

const CREDENTIAL_FIELD_KEYWORDS: &[&str] = &[
    "password",
    "passwd",
    "passcode",
    "passphrase",
    "pin",
    "secret",
    "token",
    "api_key",
    "apikey",
    "api-key",
    "private key",
    "private_key",
    "cvv",
    "cvc",
    "otp",
    "2fa",
    "mfa",
    "credential",
    "recovery key",
    "seed phrase",
];

const SENSITIVE_WINDOW_KEYWORDS: &[&str] = &[
    "1password",
    "bitwarden",
    "keepass",
    "credential manager",
    "windows security",
    "registry editor",
    "regedit",
    ".env",
    "password",
    "passphrase",
    "lastpass",
    "dashlane",
    "authenticator",
    "ssh-keygen",
    "incognito",
    "inprivate",
];

/// Metadata for the active or target desktop window.
#[pyclass(name = "ActiveWindowInfo", from_py_object)]
#[derive(Clone, Debug, PartialEq)]
pub struct ActiveWindowInfo {
    #[pyo3(get)]
    pub hwnd: isize,
    #[pyo3(get)]
    pub pid: u32,
    #[pyo3(get)]
    pub process_name: String,
    #[pyo3(get)]
    pub title: String,
    #[pyo3(get)]
    pub bbox_screen: (i32, i32, i32, i32),
    #[pyo3(get)]
    pub dpi_scale: f32,
}

#[pymethods]
impl ActiveWindowInfo {
    fn to_dict(&self, py: Python<'_>) -> PyResult<Py<PyDict>> {
        let d = PyDict::new(py);
        d.set_item("hwnd", self.hwnd)?;
        d.set_item("pid", self.pid)?;
        d.set_item("process_name", &self.process_name)?;
        d.set_item("title", &self.title)?;
        d.set_item("bbox_screen", self.bbox_screen)?;
        d.set_item("dpi_scale", self.dpi_scale)?;
        Ok(d.unbind())
    }

    fn __repr__(&self) -> String {
        format!(
            "ActiveWindowInfo(hwnd={}, pid={}, process_name={:?}, title={:?}, dpi_scale={:.2})",
            self.hwnd, self.pid, self.process_name, self.title, self.dpi_scale
        )
    }
}

/// Single visible, enabled interactive or semantic UIA control.
#[pyclass(name = "UiaControl", from_py_object)]
#[derive(Clone, Debug, PartialEq)]
pub struct UiaControl {
    #[pyo3(get)]
    pub id: u32,
    #[pyo3(get)]
    pub hwnd: isize,
    #[pyo3(get)]
    pub runtime_id: Vec<i32>,
    #[pyo3(get)]
    pub name: String,
    #[pyo3(get)]
    pub control_type: String,
    #[pyo3(get)]
    pub automation_id: String,
    #[pyo3(get)]
    pub class_name: String,
    #[pyo3(get)]
    pub value: Option<String>,
    #[pyo3(get)]
    pub bbox_screen: (i32, i32, i32, i32),
    #[pyo3(get)]
    pub bbox_normalized: (f32, f32, f32, f32),
    #[pyo3(get)]
    pub is_enabled: bool,
    #[pyo3(get)]
    pub is_offscreen: bool,
    #[pyo3(get)]
    pub is_password: bool,
    #[pyo3(get)]
    pub supported_patterns: Vec<String>,
    #[pyo3(get)]
    pub has_keyboard_focus: bool,
}

#[pymethods]
impl UiaControl {
    fn to_dict(&self, py: Python<'_>) -> PyResult<Py<PyDict>> {
        let d = PyDict::new(py);
        d.set_item("id", self.id)?;
        d.set_item("hwnd", self.hwnd)?;
        d.set_item("runtime_id", &self.runtime_id)?;
        d.set_item("name", &self.name)?;
        d.set_item("control_type", &self.control_type)?;
        d.set_item("automation_id", &self.automation_id)?;
        d.set_item("class_name", &self.class_name)?;
        d.set_item("value", &self.value)?;
        d.set_item("bbox_screen", self.bbox_screen)?;
        d.set_item("bbox_normalized", self.bbox_normalized)?;
        d.set_item("is_enabled", self.is_enabled)?;
        d.set_item("is_offscreen", self.is_offscreen)?;
        d.set_item("is_password", self.is_password)?;
        d.set_item("supported_patterns", &self.supported_patterns)?;
        d.set_item("has_keyboard_focus", self.has_keyboard_focus)?;
        Ok(d.unbind())
    }

    fn __repr__(&self) -> String {
        format!(
            "UiaControl(id={}, control_type={:?}, name={:?}, bbox_screen={:?}, is_password={})",
            self.id, self.control_type, self.name, self.bbox_screen, self.is_password
        )
    }
}

/// Snapshot of extracted UIA controls and window/frame coordinate metadata.
#[pyclass(name = "UiaSnapshot", from_py_object)]
#[derive(Clone, Debug)]
pub struct UiaSnapshot {
    #[pyo3(get)]
    pub hwnd: isize,
    #[pyo3(get)]
    pub pid: u32,
    #[pyo3(get)]
    pub process_name: String,
    #[pyo3(get)]
    pub window_title: String,
    #[pyo3(get)]
    pub dpi_scale: f32,
    #[pyo3(get)]
    pub origin_x: i32,
    #[pyo3(get)]
    pub origin_y: i32,
    #[pyo3(get)]
    pub frame_width: u32,
    #[pyo3(get)]
    pub frame_height: u32,
    #[pyo3(get)]
    pub elapsed_ms: f64,
    #[pyo3(get)]
    pub timed_out: bool,
    #[pyo3(get)]
    pub controls: Vec<UiaControl>,
    #[pyo3(get)]
    pub excluded_redacted: bool,
}

/// Case-insensitive substring matcher against `--exclude-app` patterns.
pub fn matches_exclude_pattern(process_name: &str, window_title: &str, patterns: &[String]) -> bool {
    let proc_low = process_name.to_ascii_lowercase();
    let title_low = window_title.to_ascii_lowercase();
    for pat in patterns {
        let p = pat.trim().to_ascii_lowercase();
        if p.is_empty() {
            continue;
        }
        if (!proc_low.is_empty() && proc_low.contains(&p))
            || (!title_low.is_empty() && title_low.contains(&p))
        {
            return true;
        }
    }
    false
}

#[pymethods]
impl UiaSnapshot {
    #[getter]
    fn controls_text(&self) -> String {
        format_controls_table_rust(&self.controls)
    }

    fn get_by_id(&self, id: u32) -> Option<UiaControl> {
        self.controls.iter().find(|c| c.id == id).cloned()
    }
}

/// Normalize screen pixel `bbox` `(left, top, right, bottom)` into `[0.0..1.0]` relative to frame.
pub fn normalize_bbox(
    bbox: (i32, i32, i32, i32),
    origin_x: i32,
    origin_y: i32,
    frame_width: u32,
    frame_height: u32,
) -> (f32, f32, f32, f32) {
    let fw = frame_width.max(1) as f32;
    let fh = frame_height.max(1) as f32;
    let nl = ((bbox.0 - origin_x) as f32 / fw).clamp(0.0, 1.0);
    let nt = ((bbox.1 - origin_y) as f32 / fh).clamp(0.0, 1.0);
    let nr = ((bbox.2 - origin_x) as f32 / fw).clamp(0.0, 1.0);
    let nb = ((bbox.3 - origin_y) as f32 / fh).clamp(0.0, 1.0);
    (nl, nt, nr, nb)
}

fn contains_keyword_token(haystack_lower: &str, kw: &str) -> bool {
    if !haystack_lower.contains(kw) {
        return false;
    }
    if kw == "pin" {
        return haystack_lower
            .split(|c: char| !c.is_alphanumeric())
            .any(|tok| tok == "pin" || tok == "pincode");
    }
    true
}

/// Determine whether a control or containing window represents a credential/password field.
pub fn is_credential_control_heuristic(
    name: &str,
    automation_id: &str,
    class_name: &str,
    control_type: &str,
    window_title: &str,
) -> bool {
    let name_low = name.to_ascii_lowercase();
    let aid_low = automation_id.to_ascii_lowercase();
    let cls_low = class_name.to_ascii_lowercase();
    let win_low = window_title.to_ascii_lowercase();

    for kw in CREDENTIAL_FIELD_KEYWORDS {
        if contains_keyword_token(&name_low, kw)
            || contains_keyword_token(&aid_low, kw)
            || contains_keyword_token(&cls_low, kw)
        {
            return true;
        }
    }

    let is_value_bearing = matches!(
        control_type,
        "Edit" | "Document" | "ComboBox" | "Custom" | "Text"
    );
    if is_value_bearing {
        for kw in SENSITIVE_WINDOW_KEYWORDS {
            if win_low.contains(kw) {
                return true;
            }
        }
    }
    false
}

/// Strictly scrub `value` to `"[REDACTED]"` inside Rust before crossing PyO3 when password/credential.
pub fn apply_password_redaction(
    name: &str,
    control_type: &str,
    automation_id: &str,
    class_name: &str,
    value: Option<String>,
    is_password: bool,
    window_title: &str,
) -> (bool, Option<String>) {
    let heuristic_hit = is_credential_control_heuristic(
        name,
        automation_id,
        class_name,
        control_type,
        window_title,
    );
    let redacted_flag = is_password || heuristic_hit;
    if redacted_flag {
        (true, Some(REDACTED_VALUE.to_string()))
    } else {
        (false, value)
    }
}

fn sanitize_inline_text(raw: &str, max_chars: usize) -> String {
    let mut out = String::with_capacity(raw.len().min(max_chars));
    for (count, ch) in raw.chars().enumerate() {
        if count >= max_chars {
            out.push_str("...");
            break;
        }
        match ch {
            '\r' | '\n' | '\t' => out.push(' '),
            '"' => out.push('\''),
            c if c.is_control() => {}
            c => out.push(c),
        }
    }
    out.trim().to_string()
}

/// Format extracted controls into compact one-line-per-control prompt table.
pub fn format_controls_table_rust(controls: &[UiaControl]) -> String {
    let mut lines = Vec::with_capacity(controls.len());
    for ctrl in controls {
        let name = sanitize_inline_text(&ctrl.name, 80);
        let patterns = ctrl.supported_patterns.join(",");
        let (l, t, r, b) = ctrl.bbox_screen;
        let mut line = format!(
            "#{} [{}] \"{}\" patterns=[{}] bbox=({},{},{},{})",
            ctrl.id, ctrl.control_type, name, patterns, l, t, r, b
        );
        if let Some(val) = &ctrl.value {
            let clean_val = if ctrl.is_password {
                REDACTED_VALUE.to_string()
            } else {
                sanitize_inline_text(val, 64)
            };
            if !clean_val.is_empty() {
                line.push_str(&format!(" value=\"{clean_val}\""));
            }
        }
        lines.push(line);
    }
    lines.join("\n")
}

/// Decide whether a UIA element should be assigned an interactive/semantic ID.
pub fn should_include_control(
    control_type: &str,
    name: &str,
    automation_id: &str,
    supported_patterns: &[String],
    is_enabled: bool,
    is_offscreen: bool,
    bbox: (i32, i32, i32, i32),
) -> bool {
    if !is_enabled || is_offscreen {
        return false;
    }
    let w = bbox.2 - bbox.0;
    let h = bbox.3 - bbox.1;
    if w <= 1 || h <= 1 {
        return false;
    }
    let has_patterns = !supported_patterns.is_empty();
    match control_type {
        "Button" | "Edit" | "MenuItem" | "TabItem" | "Hyperlink" | "ListItem" | "CheckBox"
        | "ComboBox" | "RadioButton" | "Slider" | "Spinner" | "SplitButton" | "TreeItem"
        | "Document" | "DataItem" | "HeaderItem" | "Thumb" | "ScrollBar" => true,
        "MenuBar" | "Menu" | "ToolBar" | "Tab" | "StatusBar" | "TitleBar" | "Calendar" => {
            has_patterns || !name.trim().is_empty()
        }
        "Text" => !name.trim().is_empty() || has_patterns,
        "Custom" => has_patterns || !name.trim().is_empty() || !automation_id.trim().is_empty(),
        "List" | "Tree" | "DataGrid" | "Table" => has_patterns,
        // Avoid filling the 250-node budget with wrapper Pane/Group/Window containers unless actionable.
        "Pane" | "Group" | "Window" => {
            supported_patterns
                .iter()
                .any(|p| matches!(p.as_str(), "Invoke" | "Value" | "Toggle" | "SelectionItem"))
        }
        _ => has_patterns,
    }
}

#[cfg(windows)]
pub(crate) mod win32_uia {
    use super::*;
    use core::ffi::c_void;
    use windows::Win32::Foundation::{CloseHandle, HWND, POINT, RECT};
    use windows::Win32::Graphics::Gdi::{MONITOR_DEFAULTTONEAREST, MonitorFromWindow};
    use windows::Win32::System::Com::{
        CLSCTX_INPROC_SERVER, COINIT_MULTITHREADED, CoCreateInstance, CoInitializeEx,
        CoUninitialize, SAFEARRAY,
    };
    use windows::Win32::System::Ole::{
        SafeArrayAccessData, SafeArrayCreateVector, SafeArrayDestroy, SafeArrayGetLBound,
        SafeArrayGetUBound, SafeArrayUnaccessData,
    };
    use windows::Win32::System::Threading::{
        OpenProcess, PROCESS_NAME_WIN32, PROCESS_QUERY_LIMITED_INFORMATION,
        QueryFullProcessImageNameW,
    };
    use windows::Win32::System::Variant::{
        VARIANT, VARIANT_0, VARIANT_0_0, VARIANT_0_0_0, VT_ARRAY, VT_BOOL, VT_BSTR, VT_I4,
        VariantClear,
    };
    use windows::Win32::UI::Accessibility::*;
    use windows::Win32::UI::HiDpi::{
        DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2, GetDpiForMonitor, GetDpiForWindow,
        MDT_EFFECTIVE_DPI, SetThreadDpiAwarenessContext,
    };
    use windows::Win32::UI::WindowsAndMessaging::{
        GA_ROOT, GetAncestor, GetForegroundWindow, GetSystemMetrics, GetWindowRect,
        GetWindowTextLengthW, GetWindowTextW, GetWindowThreadProcessId, IsIconic, IsWindow,
        IsWindowVisible, SM_CXSCREEN, SM_CYSCREEN, WindowFromPoint,
    };
    use windows::core::{BSTR, Interface, PWSTR};

    pub(crate) struct OwnedVariant(pub(crate) VARIANT);

    impl OwnedVariant {
        pub(crate) fn empty() -> Self {
            Self(VARIANT::default())
        }
    }

    impl Drop for OwnedVariant {
        fn drop(&mut self) {
            // SAFETY: Releases any owned BSTR/SAFEARRAY/IUnknown inside VARIANT.
            unsafe {
                let _ = VariantClear(&mut self.0);
            }
        }
    }

    struct OwnedSafeArray(*mut SAFEARRAY);

    impl Drop for OwnedSafeArray {
        fn drop(&mut self) {
            if !self.0.is_null() {
                // SAFETY: Destroys SAFEARRAY returned by GetRuntimeId or created for query.
                unsafe {
                    let _ = SafeArrayDestroy(self.0);
                }
            }
        }
    }

    pub(crate) struct ComScope;

    impl ComScope {
        pub(crate) fn init_mta() -> Result<Self, String> {
            // SAFETY: Initializes MTA apartment on our dedicated UIA worker thread.
            let hr = unsafe { CoInitializeEx(None, COINIT_MULTITHREADED) };
            if hr.is_err() && hr.0 != 0x0000_0001_u32 as i32 {
                // S_FALSE (1) means already initialized on this thread.
                return Err(format!("CoInitializeEx failed: 0x{:08x}", hr.0 as u32));
            }
            // SAFETY: Enables Per-Monitor v2 DPI awareness on this worker thread.
            unsafe {
                let _ = SetThreadDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2);
            }
            Ok(Self)
        }
    }

    impl Drop for ComScope {
        fn drop(&mut self) {
            // SAFETY: Balanced with CoInitializeEx on the same worker thread after all COM refs drop.
            unsafe {
                CoUninitialize();
            }
        }
    }

    fn control_type_label(ct: UIA_CONTROLTYPE_ID) -> &'static str {
        if ct == UIA_ButtonControlTypeId {
            "Button"
        } else if ct == UIA_EditControlTypeId {
            "Edit"
        } else if ct == UIA_MenuItemControlTypeId {
            "MenuItem"
        } else if ct == UIA_TabItemControlTypeId {
            "TabItem"
        } else if ct == UIA_HyperlinkControlTypeId {
            "Hyperlink"
        } else if ct == UIA_ListItemControlTypeId {
            "ListItem"
        } else if ct == UIA_CheckBoxControlTypeId {
            "CheckBox"
        } else if ct == UIA_ComboBoxControlTypeId {
            "ComboBox"
        } else if ct == UIA_DocumentControlTypeId {
            "Document"
        } else if ct == UIA_RadioButtonControlTypeId {
            "RadioButton"
        } else if ct == UIA_SliderControlTypeId {
            "Slider"
        } else if ct == UIA_SpinnerControlTypeId {
            "Spinner"
        } else if ct == UIA_SplitButtonControlTypeId {
            "SplitButton"
        } else if ct == UIA_TreeItemControlTypeId {
            "TreeItem"
        } else if ct == UIA_TreeControlTypeId {
            "Tree"
        } else if ct == UIA_ListControlTypeId {
            "List"
        } else if ct == UIA_TabControlTypeId {
            "Tab"
        } else if ct == UIA_MenuControlTypeId {
            "Menu"
        } else if ct == UIA_MenuBarControlTypeId {
            "MenuBar"
        } else if ct == UIA_ToolBarControlTypeId {
            "ToolBar"
        } else if ct == UIA_StatusBarControlTypeId {
            "StatusBar"
        } else if ct == UIA_TitleBarControlTypeId {
            "TitleBar"
        } else if ct == UIA_ScrollBarControlTypeId {
            "ScrollBar"
        } else if ct == UIA_ThumbControlTypeId {
            "Thumb"
        } else if ct == UIA_DataGridControlTypeId {
            "DataGrid"
        } else if ct == UIA_DataItemControlTypeId {
            "DataItem"
        } else if ct == UIA_HeaderControlTypeId {
            "Header"
        } else if ct == UIA_HeaderItemControlTypeId {
            "HeaderItem"
        } else if ct == UIA_TableControlTypeId {
            "Table"
        } else if ct == UIA_TextControlTypeId {
            "Text"
        } else if ct == UIA_ImageControlTypeId {
            "Image"
        } else if ct == UIA_PaneControlTypeId {
            "Pane"
        } else if ct == UIA_GroupControlTypeId {
            "Group"
        } else if ct == UIA_WindowControlTypeId {
            "Window"
        } else if ct == UIA_CalendarControlTypeId {
            "Calendar"
        } else if ct == UIA_CustomControlTypeId {
            "Custom"
        } else {
            "Control"
        }
    }

    fn variant_as_bool(v: &VARIANT) -> bool {
        // SAFETY: Reading discriminant `vt` and matching `boolVal` when `vt == VT_BOOL`.
        unsafe {
            let inner = &v.Anonymous.Anonymous;
            if inner.vt == VT_BOOL {
                inner.Anonymous.boolVal.0 != 0
            } else {
                false
            }
        }
    }

    fn bstr_to_string(b: &BSTR) -> String {
        String::from_utf16_lossy(b)
    }

    fn variant_as_bstr_string(v: &VARIANT) -> Option<String> {
        // SAFETY: Reading `bstrVal` only when `vt == VT_BSTR`.
        unsafe {
            let inner = &v.Anonymous.Anonymous;
            if inner.vt == VT_BSTR {
                let s = bstr_to_string(&inner.Anonymous.bstrVal);
                Some(s)
            } else {
                None
            }
        }
    }

    fn read_safearray_i32(psa: *mut SAFEARRAY) -> Vec<i32> {
        if psa.is_null() {
            return Vec::new();
        }
        // SAFETY: Accessing 1D VT_I4 SAFEARRAY bounds and elements with balanced UnaccessData.
        unsafe {
            let Ok(lb) = SafeArrayGetLBound(psa, 1) else {
                return Vec::new();
            };
            let Ok(ub) = SafeArrayGetUBound(psa, 1) else {
                return Vec::new();
            };
            if ub < lb {
                return Vec::new();
            }
            let len = (ub - lb + 1) as usize;
            let mut ptr: *mut c_void = core::ptr::null_mut();
            if SafeArrayAccessData(psa, &mut ptr).is_err() || ptr.is_null() {
                return Vec::new();
            }
            let out = std::slice::from_raw_parts(ptr as *const i32, len).to_vec();
            let _ = SafeArrayUnaccessData(psa);
            out
        }
    }

    fn variant_as_i32_vec(v: &VARIANT) -> Vec<i32> {
        // SAFETY: Checking `vt` equals `VT_ARRAY | VT_I4` before reading `parray`.
        unsafe {
            let inner = &v.Anonymous.Anonymous;
            if inner.vt.0 == (VT_ARRAY.0 | VT_I4.0) {
                read_safearray_i32(inner.Anonymous.parray)
            } else {
                Vec::new()
            }
        }
    }

    pub(crate) fn make_i32_safearray_variant(items: &[i32]) -> Result<OwnedVariant, String> {
        if items.is_empty() {
            return Err("ValueError: runtime_id cannot be empty".to_string());
        }
        // SAFETY: Creating a 1D VT_I4 SAFEARRAY and populating it inside SafeArrayAccessData.
        unsafe {
            let psa = SafeArrayCreateVector(VT_I4, 0, items.len() as u32);
            if psa.is_null() {
                return Err("SafeArrayCreateVector failed".to_string());
            }
            let mut ptr: *mut c_void = core::ptr::null_mut();
            if let Err(e) = SafeArrayAccessData(psa, &mut ptr) {
                let _ = SafeArrayDestroy(psa);
                return Err(format!("SafeArrayAccessData failed: {e}"));
            }
            if ptr.is_null() {
                let _ = SafeArrayUnaccessData(psa);
                let _ = SafeArrayDestroy(psa);
                return Err("SafeArrayAccessData returned null".to_string());
            }
            std::ptr::copy_nonoverlapping(items.as_ptr(), ptr as *mut i32, items.len());
            let _ = SafeArrayUnaccessData(psa);
            let mut var = VARIANT::default();
            var.Anonymous = VARIANT_0 {
                Anonymous: core::mem::ManuallyDrop::new(VARIANT_0_0 {
                    vt: windows::Win32::System::Variant::VARENUM(VT_ARRAY.0 | VT_I4.0),
                    wReserved1: 0,
                    wReserved2: 0,
                    wReserved3: 0,
                    Anonymous: VARIANT_0_0_0 { parray: psa },
                }),
            };
            Ok(OwnedVariant(var))
        }
    }

    pub fn query_window_meta_win32(target_hwnd: Option<isize>) -> ActiveWindowInfo {
        // SAFETY: Setting Per-Monitor v2 awareness temporarily for accurate physical coords.
        let prev_ctx = unsafe { SetThreadDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2) };
        let hwnd = match target_hwnd.filter(|&h| h > 0) {
            Some(h) => HWND(h as *mut c_void),
            // SAFETY: Win32 foreground window lookup.
            None => unsafe { GetForegroundWindow() },
        };
        let hwnd_val = hwnd.0 as isize;
        let (pid, process_name, title, bbox_screen, dpi_scale) = if hwnd_val != 0
            // SAFETY: Validating HWND before querying title, PID, rect, and DPI.
            && unsafe { IsWindow(Some(hwnd)).as_bool() }
        {
            let mut pid = 0u32;
            // SAFETY: Writing PID for valid HWND.
            unsafe {
                let _ = GetWindowThreadProcessId(hwnd, Some(&mut pid));
            }
            let proc_name = if pid != 0 {
                query_process_name(pid)
            } else {
                String::new()
            };
            let title = read_window_title(hwnd);
            let mut rect = RECT::default();
            // SAFETY: Reading physical window bounding rect.
            let ok_rect = unsafe { GetWindowRect(hwnd, &mut rect).is_ok() };
            let bbox = if ok_rect {
                (rect.left, rect.top, rect.right, rect.bottom)
            } else {
                (0, 0, 0, 0)
            };
            let dpi = query_hwnd_dpi_scale(hwnd);
            (pid, proc_name, title, bbox, dpi)
        } else {
            (0, String::new(), String::new(), (0, 0, 0, 0), 1.0)
        };
        if !prev_ctx.is_invalid() {
            // SAFETY: Restoring caller thread DPI awareness context.
            unsafe {
                let _ = SetThreadDpiAwarenessContext(prev_ctx);
            }
        }
        ActiveWindowInfo {
            hwnd: hwnd_val,
            pid,
            process_name,
            title,
            bbox_screen,
            dpi_scale,
        }
    }

    fn read_window_title(hwnd: HWND) -> String {
        // SAFETY: Querying window text length and copying UTF-16 buffer for valid HWND.
        unsafe {
            let len = GetWindowTextLengthW(hwnd);
            if len <= 0 {
                return String::new();
            }
            let mut buf = vec![0u16; (len as usize) + 2];
            let copied = GetWindowTextW(hwnd, &mut buf);
            if copied <= 0 {
                return String::new();
            }
            String::from_utf16_lossy(&buf[..copied as usize])
                .trim()
                .to_string()
        }
    }

    fn query_process_name(pid: u32) -> String {
        // SAFETY: Opening limited query handle and reading executable path; Handle closed before return.
        unsafe {
            let Ok(hproc) = OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, false, pid) else {
                return String::new();
            };
            let mut buf = vec![0u16; 512];
            let mut size = buf.len() as u32;
            let ok = QueryFullProcessImageNameW(
                hproc,
                PROCESS_NAME_WIN32,
                PWSTR(buf.as_mut_ptr()),
                &mut size,
            )
            .is_ok();
            let _ = CloseHandle(hproc);
            if !ok || size == 0 {
                return String::new();
            }
            let full = String::from_utf16_lossy(&buf[..size as usize]);
            full.rsplit(['\\', '/']).next().unwrap_or("").to_string()
        }
    }

    fn query_hwnd_dpi_scale(hwnd: HWND) -> f32 {
        // SAFETY: Querying Win10 per-window DPI, falling back to MonitorFromWindow/GetDpiForMonitor.
        unsafe {
            let dpi = GetDpiForWindow(hwnd);
            if dpi > 0 {
                return (dpi as f32 / 96.0).max(1.0);
            }
            let hmon = MonitorFromWindow(hwnd, MONITOR_DEFAULTTONEAREST);
            if !hmon.is_invalid() {
                let mut dpix = 96u32;
                let mut dpiy = 96u32;
                if GetDpiForMonitor(hmon, MDT_EFFECTIVE_DPI, &mut dpix, &mut dpiy).is_ok()
                    && dpix > 0
                {
                    return (dpix as f32 / 96.0).max(1.0);
                }
            }
            1.0
        }
    }

    pub(crate) fn create_uia_automation(timeout_ms: u64) -> Result<IUIAutomation, String> {
        // SAFETY: Creating CUIAutomation8 (or fallback CUIAutomation) inside initialized MTA apartment.
        unsafe {
            let uia: IUIAutomation = CoCreateInstance(&CUIAutomation8, None, CLSCTX_INPROC_SERVER)
                .or_else(|_| CoCreateInstance(&CUIAutomation, None, CLSCTX_INPROC_SERVER))
                .map_err(|e| format!("CoCreateInstance(CUIAutomation) failed: {e}"))?;
            if let Ok(uia2) = uia.cast::<IUIAutomation2>() {
                let conn_ms = timeout_ms.clamp(25, 500) as u32;
                let tx_ms = timeout_ms.clamp(25, 10_000) as u32;
                let _ = uia2.SetConnectionTimeout(conn_ms);
                let _ = uia2.SetTransactionTimeout(tx_ms);
            }
            Ok(uia)
        }
    }

    fn build_cache_request(uia: &IUIAutomation) -> Result<IUIAutomationCacheRequest, String> {
        // SAFETY: Constructing single IUIAutomationCacheRequest for element properties & patterns.
        unsafe {
            let req = uia
                .CreateCacheRequest()
                .map_err(|e| format!("CreateCacheRequest failed: {e}"))?;
            req.SetTreeScope(TreeScope_Element)
                .map_err(|e| format!("SetTreeScope failed: {e}"))?;
            if let Ok(cond) = uia.ControlViewCondition() {
                let _ = req.SetTreeFilter(&cond);
            }
            for prop in [
                UIA_NamePropertyId,
                UIA_ControlTypePropertyId,
                UIA_AutomationIdPropertyId,
                UIA_ClassNamePropertyId,
                UIA_BoundingRectanglePropertyId,
                UIA_IsEnabledPropertyId,
                UIA_IsOffscreenPropertyId,
                UIA_IsPasswordPropertyId,
                UIA_NativeWindowHandlePropertyId,
                UIA_HasKeyboardFocusPropertyId,
                UIA_RuntimeIdPropertyId,
                UIA_ValueValuePropertyId,
                UIA_IsInvokePatternAvailablePropertyId,
                UIA_IsValuePatternAvailablePropertyId,
                UIA_IsTogglePatternAvailablePropertyId,
                UIA_IsSelectionItemPatternAvailablePropertyId,
                UIA_IsScrollPatternAvailablePropertyId,
                UIA_IsExpandCollapsePatternAvailablePropertyId,
            ] {
                let _ = req.AddProperty(prop);
            }
            Ok(req)
        }
    }

    fn read_cached_bool_prop(el: &IUIAutomationElement, prop: UIA_PROPERTY_ID) -> bool {
        let mut var = OwnedVariant::empty();
        // SAFETY: Reading cached VARIANT property into stack-owned OwnedVariant.
        if let Ok(v) = unsafe { el.GetCachedPropertyValue(prop) } {
            var.0 = v;
            return variant_as_bool(&var.0);
        }
        false
    }

    fn read_cached_value_prop(el: &IUIAutomationElement) -> Option<String> {
        let mut var = OwnedVariant::empty();
        // SAFETY: Reading cached UIA_ValueValuePropertyId into OwnedVariant.
        if let Ok(v) = unsafe { el.GetCachedPropertyValue(UIA_ValueValuePropertyId) } {
            var.0 = v;
            if let Some(s) = variant_as_bstr_string(&var.0) {
                return Some(s);
            }
        }
        None
    }

    fn read_cached_runtime_id(el: &IUIAutomationElement) -> Vec<i32> {
        let mut var = OwnedVariant::empty();
        // SAFETY: Reading cached UIA_RuntimeIdPropertyId SAFEARRAY into OwnedVariant.
        if let Ok(v) = unsafe { el.GetCachedPropertyValue(UIA_RuntimeIdPropertyId) } {
            var.0 = v;
            let ids = variant_as_i32_vec(&var.0);
            if !ids.is_empty() {
                return ids;
            }
        }
        // SAFETY: Fallback to GetRuntimeId with RAII OwnedSafeArray destructor.
        if let Ok(psa) = unsafe { el.GetRuntimeId() } {
            let owned = OwnedSafeArray(psa);
            return read_safearray_i32(owned.0);
        }
        Vec::new()
    }

    pub fn extract_uia_tree_sync(
        req: ExtractRequest,
    ) -> Result<UiaSnapshot, String> {
        let started = Instant::now();
        let deadline = started + Duration::from_millis(req.timeout_ms);
        let meta = query_window_meta_win32(req.hwnd);
        let (frame_w, frame_h) = if req.frame_width > 0 && req.frame_height > 0 {
            (req.frame_width, req.frame_height)
        } else {
            // SAFETY: Querying primary screen physical size under Per-Monitor v2 awareness.
            let (sw, sh) = unsafe { (GetSystemMetrics(SM_CXSCREEN), GetSystemMetrics(SM_CYSCREEN)) };
            (sw.max(1) as u32, sh.max(1) as u32)
        };

        if meta.hwnd == 0 {
            return Ok(UiaSnapshot {
                hwnd: 0,
                pid: 0,
                process_name: String::new(),
                window_title: String::new(),
                dpi_scale: 1.0,
                origin_x: req.origin_x,
                origin_y: req.origin_y,
                frame_width: frame_w,
                frame_height: frame_h,
                elapsed_ms: started.elapsed().as_secs_f64() * 1000.0,
                timed_out: false,
                controls: Vec::new(),
                excluded_redacted: false,
            });
        }

        let target_hwnd = HWND(meta.hwnd as *mut c_void);
        // SAFETY: Checking visibility/minimized state for valid target_hwnd.
        let skip_window = unsafe {
            !IsWindowVisible(target_hwnd).as_bool() || IsIconic(target_hwnd).as_bool()
        };
        if skip_window {
            return Ok(UiaSnapshot {
                hwnd: meta.hwnd,
                pid: meta.pid,
                process_name: meta.process_name,
                window_title: meta.title,
                dpi_scale: meta.dpi_scale,
                origin_x: req.origin_x,
                origin_y: req.origin_y,
                frame_width: frame_w,
                frame_height: frame_h,
                elapsed_ms: started.elapsed().as_secs_f64() * 1000.0,
                timed_out: false,
                controls: Vec::new(),
                excluded_redacted: false,
            });
        }

        let _com = ComScope::init_mta()?;
        let mut controls: Vec<UiaControl> = Vec::new();
        let mut timed_out = false;

        {
            let uia = create_uia_automation(req.timeout_ms)?;
            let cache_req = build_cache_request(&uia)?;
            let walker = unsafe {
                uia.ControlViewWalker()
                    .map_err(|e| format!("ControlViewWalker failed: {e}"))?
            };
            let root = unsafe {
                uia.ElementFromHandleBuildCache(target_hwnd, &cache_req)
                    .map_err(|e| format!("ElementFromHandleBuildCache failed: {e}"))?
            };

            let mut stack: Vec<(IUIAutomationElement, usize)> = vec![(root, 0)];
            let mut visited = 0usize;
            let max_visited = req.max_controls.saturating_mul(16).max(500);
            let mut seen_rids: HashSet<Vec<i32>> = HashSet::new();

            while let Some((el, depth)) = stack.pop() {
                if Instant::now() >= deadline {
                    timed_out = true;
                    break;
                }
                if controls.len() >= req.max_controls || visited >= max_visited {
                    break;
                }
                visited += 1;

                let is_enabled = unsafe { el.CachedIsEnabled() }.is_ok_and(|b| b.as_bool());
                let is_offscreen = unsafe { el.CachedIsOffscreen() }.is_ok_and(|b| b.as_bool());
                let rect = unsafe { el.CachedBoundingRectangle() }.unwrap_or_default();
                let bbox_screen = (rect.left, rect.top, rect.right, rect.bottom);

                let ct_id = unsafe { el.CachedControlType() }.unwrap_or(UIA_CustomControlTypeId);
                let control_type = control_type_label(ct_id).to_string();
                let name = unsafe { el.CachedName() }
                    .map(|b: BSTR| bstr_to_string(&b))
                    .unwrap_or_default();
                let automation_id = unsafe { el.CachedAutomationId() }
                    .map(|b: BSTR| bstr_to_string(&b))
                    .unwrap_or_default();
                let class_name = unsafe { el.CachedClassName() }
                    .map(|b: BSTR| bstr_to_string(&b))
                    .unwrap_or_default();
                let raw_is_password = unsafe { el.CachedIsPassword() }.is_ok_and(|b| b.as_bool());
                let has_keyboard_focus =
                    unsafe { el.CachedHasKeyboardFocus() }.is_ok_and(|b| b.as_bool());
                let el_hwnd = unsafe { el.CachedNativeWindowHandle() }
                    .map(|h| h.0 as isize)
                    .ok()
                    .filter(|&h| h != 0)
                    .unwrap_or(meta.hwnd);

                let mut supported_patterns = Vec::new();
                for (prop_id, pat_name) in [
                    (UIA_IsInvokePatternAvailablePropertyId, "Invoke"),
                    (UIA_IsValuePatternAvailablePropertyId, "Value"),
                    (UIA_IsTogglePatternAvailablePropertyId, "Toggle"),
                    (UIA_IsSelectionItemPatternAvailablePropertyId, "SelectionItem"),
                    (UIA_IsScrollPatternAvailablePropertyId, "Scroll"),
                    (UIA_IsExpandCollapsePatternAvailablePropertyId, "ExpandCollapse"),
                ] {
                    if read_cached_bool_prop(&el, prop_id) {
                        supported_patterns.push(pat_name.to_string());
                    }
                }

                if depth > 0
                    && should_include_control(
                        &control_type,
                        &name,
                        &automation_id,
                        &supported_patterns,
                        is_enabled,
                        is_offscreen,
                        bbox_screen,
                    )
                {
                    let runtime_id = read_cached_runtime_id(&el);
                    let dup = !runtime_id.is_empty() && !seen_rids.insert(runtime_id.clone());
                    if !dup {
                        let pre_heuristic = is_credential_control_heuristic(
                            &name,
                            &automation_id,
                            &class_name,
                            &control_type,
                            &meta.title,
                        );
                        // Defense-in-depth: never read raw Value text when password/credential.
                        let raw_val = if raw_is_password || pre_heuristic {
                            None
                        } else if supported_patterns.iter().any(|p| p == "Value") {
                            read_cached_value_prop(&el)
                        } else {
                            None
                        };
                        let (is_password, value) = apply_password_redaction(
                            &name,
                            &control_type,
                            &automation_id,
                            &class_name,
                            raw_val,
                            raw_is_password,
                            &meta.title,
                        );
                        let bbox_normalized = normalize_bbox(
                            bbox_screen,
                            req.origin_x,
                            req.origin_y,
                            frame_w,
                            frame_h,
                        );
                        let next_id = (controls.len() + 1) as u32;
                        controls.push(UiaControl {
                            id: next_id,
                            hwnd: el_hwnd,
                            runtime_id,
                            name,
                            control_type,
                            automation_id,
                            class_name,
                            value,
                            bbox_screen,
                            bbox_normalized,
                            is_enabled,
                            is_offscreen,
                            is_password,
                            supported_patterns,
                            has_keyboard_focus,
                        });
                    }
                }

                if depth < req.max_depth && controls.len() < req.max_controls {
                    let mut children = Vec::new();
                    let mut cur = unsafe { walker.GetFirstChildElementBuildCache(&el, &cache_req) }.ok();
                    while let Some(child) = cur {
                        if Instant::now() >= deadline {
                            timed_out = true;
                            break;
                        }
                        let next =
                            unsafe { walker.GetNextSiblingElementBuildCache(&child, &cache_req) }
                                .ok();
                        children.push(child);
                        if children.len() >= 128 {
                            break;
                        }
                        cur = next;
                    }
                    for child in children.into_iter().rev() {
                        stack.push((child, depth + 1));
                    }
                }
            }
        }

        Ok(UiaSnapshot {
            hwnd: meta.hwnd,
            pid: meta.pid,
            process_name: meta.process_name,
            window_title: meta.title,
            dpi_scale: meta.dpi_scale,
            origin_x: req.origin_x,
            origin_y: req.origin_y,
            frame_width: frame_w,
            frame_height: frame_h,
            elapsed_ms: started.elapsed().as_secs_f64() * 1000.0,
            timed_out,
            controls,
            excluded_redacted: false,
        })
    }

    pub fn refresh_element_bbox_sync(
        runtime_id: Vec<i32>,
        target_hwnd: Option<isize>,
        timeout_ms: u64,
    ) -> Result<Option<(i32, i32, i32, i32)>, String> {
        if runtime_id.is_empty() {
            return Ok(None);
        }
        let _com = ComScope::init_mta()?;
        let uia = create_uia_automation(timeout_ms)?;
        let rid_var = make_i32_safearray_variant(&runtime_id)?;
        // SAFETY: Creating property condition for UIA_RuntimeIdPropertyId and searching target HWND/root.
        unsafe {
            let cond = uia
                .CreatePropertyCondition(UIA_RuntimeIdPropertyId, &rid_var.0)
                .map_err(|e| format!("CreatePropertyCondition(RuntimeId) failed: {e}"))?;

            let mut found: Option<IUIAutomationElement> = None;
            let search_hwnd = target_hwnd
                .filter(|&h| h > 0)
                .map(|h| HWND(h as *mut c_void))
                .unwrap_or_else(|| GetForegroundWindow());
            if !search_hwnd.0.is_null()
                && IsWindow(Some(search_hwnd)).as_bool()
                && let Ok(scope_el) = uia.ElementFromHandle(search_hwnd)
            {
                found = scope_el.FindFirst(TreeScope_Subtree, &cond).ok();
            }
            if found.is_none()
                && target_hwnd.is_none()
                && let Ok(root) = uia.GetRootElement()
            {
                found = root.FindFirst(TreeScope_Descendants, &cond).ok();
            }
            let Some(el) = found else {
                return Ok(None);
            };
            let rect = el
                .CurrentBoundingRectangle()
                .map_err(|e| format!("CurrentBoundingRectangle failed: {e}"))?;
            Ok(Some((rect.left, rect.top, rect.right, rect.bottom)))
        }
    }

    pub fn resolve_element_at_point_sync(
        x: i32,
        y: i32,
        timeout_ms: u64,
    ) -> Result<Option<PointElementInfo>, String> {
        let pt = POINT { x, y };
        // SAFETY: WindowFromPoint and GetAncestor only inspect HWND hierarchy at physical coordinates.
        let pt_hwnd = unsafe { WindowFromPoint(pt) };
        let root_hwnd = if !pt_hwnd.0.is_null() {
            unsafe { GetAncestor(pt_hwnd, GA_ROOT) }
        } else {
            HWND::default()
        };
        let meta_hwnd = if !root_hwnd.0.is_null() && unsafe { IsWindow(Some(root_hwnd)).as_bool() } {
            Some(root_hwnd.0 as isize)
        } else if !pt_hwnd.0.is_null() && unsafe { IsWindow(Some(pt_hwnd)).as_bool() } {
            Some(pt_hwnd.0 as isize)
        } else {
            None
        };
        let mut meta = query_window_meta_win32(meta_hwnd);

        let _com = ComScope::init_mta()?;
        let uia = create_uia_automation(timeout_ms)?;
        let cache_req = build_cache_request(&uia)?;

        let hit = unsafe { uia.ElementFromPointBuildCache(pt, &cache_req) };
        let Ok(el) = hit else {
            if meta.hwnd <= 0 && meta.title.is_empty() {
                return Ok(None);
            }
            return Ok(Some(PointElementInfo {
                hwnd: meta.hwnd,
                pid: meta.pid,
                process_name: meta.process_name,
                window_title: meta.title,
                runtime_id: Vec::new(),
                name: String::new(),
                control_type: String::new(),
                automation_id: String::new(),
                class_name: String::new(),
                bbox_screen: (0, 0, 0, 0),
                is_enabled: true,
                is_password: false,
                supported_patterns: Vec::new(),
            }));
        };

        let is_enabled = unsafe { el.CachedIsEnabled() }.is_ok_and(|b| b.as_bool());
        let rect = unsafe { el.CachedBoundingRectangle() }.unwrap_or_default();
        let bbox_screen = (rect.left, rect.top, rect.right, rect.bottom);
        let ct_id = unsafe { el.CachedControlType() }.unwrap_or(UIA_CustomControlTypeId);
        let control_type = control_type_label(ct_id).to_string();
        let name = unsafe { el.CachedName() }
            .map(|b: BSTR| bstr_to_string(&b))
            .unwrap_or_default();
        let automation_id = unsafe { el.CachedAutomationId() }
            .map(|b: BSTR| bstr_to_string(&b))
            .unwrap_or_default();
        let class_name = unsafe { el.CachedClassName() }
            .map(|b: BSTR| bstr_to_string(&b))
            .unwrap_or_default();
        let raw_is_password = unsafe { el.CachedIsPassword() }.is_ok_and(|b| b.as_bool());
        let el_hwnd = unsafe { el.CachedNativeWindowHandle() }
            .map(|h| h.0 as isize)
            .ok()
            .filter(|&h| h != 0)
            .unwrap_or(meta.hwnd);
        if meta.title.is_empty() && el_hwnd > 0 && el_hwnd != meta.hwnd {
            let root_of_el = unsafe { GetAncestor(HWND(el_hwnd as *mut c_void), GA_ROOT) };
            let lookup_hwnd = if !root_of_el.0.is_null() {
                Some(root_of_el.0 as isize)
            } else {
                Some(el_hwnd)
            };
            meta = query_window_meta_win32(lookup_hwnd);
        }

        let mut supported_patterns = Vec::new();
        for (prop_id, pat_name) in [
            (UIA_IsInvokePatternAvailablePropertyId, "Invoke"),
            (UIA_IsValuePatternAvailablePropertyId, "Value"),
            (UIA_IsTogglePatternAvailablePropertyId, "Toggle"),
            (UIA_IsSelectionItemPatternAvailablePropertyId, "SelectionItem"),
            (UIA_IsScrollPatternAvailablePropertyId, "Scroll"),
            (UIA_IsExpandCollapsePatternAvailablePropertyId, "ExpandCollapse"),
        ] {
            if read_cached_bool_prop(&el, prop_id) {
                supported_patterns.push(pat_name.to_string());
            }
        }
        let runtime_id = read_cached_runtime_id(&el);

        Ok(Some(build_point_element_info(
            if el_hwnd > 0 { el_hwnd } else { meta.hwnd },
            meta.pid,
            meta.process_name,
            meta.title,
            runtime_id,
            name,
            control_type,
            automation_id,
            class_name,
            bbox_screen,
            is_enabled,
            raw_is_password,
            supported_patterns,
        )))
    }
}

#[cfg(not(windows))]
mod win32_uia {
    use super::*;

    pub fn query_window_meta_win32(_target_hwnd: Option<isize>) -> ActiveWindowInfo {
        ActiveWindowInfo {
            hwnd: 0,
            pid: 0,
            process_name: String::new(),
            title: String::new(),
            bbox_screen: (0, 0, 0, 0),
            dpi_scale: 1.0,
        }
    }

    pub fn extract_uia_tree_sync(_req: ExtractRequest) -> Result<UiaSnapshot, String> {
        Err("Windows UIA COM requires Windows".to_string())
    }

    pub fn refresh_element_bbox_sync(
        _runtime_id: Vec<i32>,
        _target_hwnd: Option<isize>,
        _timeout_ms: u64,
    ) -> Result<Option<(i32, i32, i32, i32)>, String> {
        Err("Windows UIA COM requires Windows".to_string())
    }

    pub fn resolve_element_at_point_sync(
        _x: i32,
        _y: i32,
        _timeout_ms: u64,
    ) -> Result<Option<PointElementInfo>, String> {
        Err("Windows UIA COM requires Windows".to_string())
    }
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct PointElementInfo {
    pub hwnd: isize,
    pub pid: u32,
    pub process_name: String,
    pub window_title: String,
    pub runtime_id: Vec<i32>,
    pub name: String,
    pub control_type: String,
    pub automation_id: String,
    pub class_name: String,
    pub bbox_screen: (i32, i32, i32, i32),
    pub is_enabled: bool,
    pub is_password: bool,
    pub supported_patterns: Vec<String>,
}

#[allow(clippy::too_many_arguments)]
fn build_point_element_info(
    hwnd: isize,
    pid: u32,
    process_name: String,
    window_title: String,
    runtime_id: Vec<i32>,
    name: String,
    control_type: String,
    automation_id: String,
    class_name: String,
    bbox_screen: (i32, i32, i32, i32),
    is_enabled: bool,
    raw_is_password: bool,
    supported_patterns: Vec<String>,
) -> PointElementInfo {
    let (is_password, _) = apply_password_redaction(
        &name,
        &control_type,
        &automation_id,
        &class_name,
        None,
        raw_is_password,
        &window_title,
    );
    PointElementInfo {
        hwnd,
        pid,
        process_name,
        window_title,
        runtime_id,
        name,
        control_type,
        automation_id,
        class_name,
        bbox_screen,
        is_enabled,
        is_password,
        supported_patterns,
    }
}

#[derive(Clone, Debug)]
pub struct ExtractRequest {
    pub hwnd: Option<isize>,
    pub timeout_ms: u64,
    pub max_controls: usize,
    pub max_depth: usize,
    pub origin_x: i32,
    pub origin_y: i32,
    pub frame_width: u32,
    pub frame_height: u32,
}

type BboxRect = (i32, i32, i32, i32);
type RefreshBboxReply = mpsc::SyncSender<Result<Option<BboxRect>, String>>;
type ElementAtPointReply = mpsc::SyncSender<Result<Option<PointElementInfo>, String>>;

enum WorkerJob {
    Extract {
        req: ExtractRequest,
        reply: mpsc::SyncSender<Result<UiaSnapshot, String>>,
    },
    RefreshBbox {
        runtime_id: Vec<i32>,
        hwnd: Option<isize>,
        timeout_ms: u64,
        reply: RefreshBboxReply,
    },
    ElementAtPoint {
        x: i32,
        y: i32,
        timeout_ms: u64,
        reply: ElementAtPointReply,
    },
}

struct WorkerHandle {
    tx: mpsc::Sender<WorkerJob>,
    orphaned: Arc<AtomicBool>,
}

struct OrphanWorkerGuard(Arc<AtomicBool>);

impl Drop for OrphanWorkerGuard {
    fn drop(&mut self) {
        if self.0.load(Ordering::Acquire) {
            ORPHAN_WORKERS.fetch_sub(1, Ordering::AcqRel);
        }
    }
}

static WORKER_SLOT: Mutex<Option<WorkerHandle>> = Mutex::new(None);
static ORPHAN_WORKERS: AtomicUsize = AtomicUsize::new(0);

fn spawn_uia_worker() -> Result<WorkerHandle, String> {
    let (tx, rx) = mpsc::channel::<WorkerJob>();
    let orphaned = Arc::new(AtomicBool::new(false));
    let orphaned_worker = Arc::clone(&orphaned);
    thread::Builder::new()
        .name("sushi-uia-mta".to_string())
        .spawn(move || {
            let _orphan_guard = OrphanWorkerGuard(Arc::clone(&orphaned_worker));
            #[cfg(windows)]
            let _thread_com = win32_uia::ComScope::init_mta().ok();
            while let Ok(job) = rx.recv() {
                match job {
                    WorkerJob::Extract { req, reply } => {
                        let _ = reply.send(win32_uia::extract_uia_tree_sync(req));
                    }
                    WorkerJob::RefreshBbox {
                        runtime_id,
                        hwnd,
                        timeout_ms,
                        reply,
                    } => {
                        let _ = reply.send(win32_uia::refresh_element_bbox_sync(
                            runtime_id, hwnd, timeout_ms,
                        ));
                    }
                    WorkerJob::ElementAtPoint {
                        x,
                        y,
                        timeout_ms,
                        reply,
                    } => {
                        let _ = reply.send(win32_uia::resolve_element_at_point_sync(
                            x, y, timeout_ms,
                        ));
                    }
                }
                if orphaned_worker.load(Ordering::Acquire) {
                    break;
                }
            }
        })
        .map_err(|e| format!("Failed to spawn UIA worker thread: {e}"))?;
    Ok(WorkerHandle { tx, orphaned })
}

fn dispatch_worker_job<T: Send + 'static>(
    timeout_ms: u64,
    make_job: impl FnOnce(mpsc::SyncSender<Result<T, String>>) -> WorkerJob,
    timeout_err: impl FnOnce() -> T,
    fail_with_timeout_value: bool,
) -> Result<T, String> {
    let (reply_tx, reply_rx) = mpsc::sync_channel::<Result<T, String>>(1);
    let job = make_job(reply_tx);
    let tx = {
        let mut guard = WORKER_SLOT
            .lock()
            .map_err(|_| "RuntimeError: UIA worker mutex poisoned".to_string())?;
        if guard.is_none() {
            if ORPHAN_WORKERS.load(Ordering::Acquire) >= MAX_ORPHAN_UIA_WORKERS {
                return Err("RuntimeError: UIA worker pool saturated by wedged COM calls".to_string());
            }
            *guard = Some(spawn_uia_worker()?);
        }
        guard.as_ref().expect("worker initialized").tx.clone()
    };

    if tx.send(job).is_err() {
        if let Ok(mut guard) = WORKER_SLOT.lock() {
            *guard = None;
        }
        return Err("RuntimeError: UIA worker disconnected".to_string());
    }

    match reply_rx.recv_timeout(Duration::from_millis(timeout_ms)) {
        Ok(res) => res,
        Err(mpsc::RecvTimeoutError::Timeout) => {
            // Detach potentially wedged COM worker so future queries never block behind it.
            if let Ok(mut guard) = WORKER_SLOT.lock()
                && let Some(handle) = guard.take()
            {
                handle.orphaned.store(true, Ordering::Release);
                ORPHAN_WORKERS.fetch_add(1, Ordering::AcqRel);
            }
            if fail_with_timeout_value {
                Ok(timeout_err())
            } else {
                Err(format!("TimeoutError: UIA query exceeded {timeout_ms}ms"))
            }
        }
        Err(mpsc::RecvTimeoutError::Disconnected) => {
            if let Ok(mut guard) = WORKER_SLOT.lock() {
                *guard = None;
            }
            Err("RuntimeError: UIA worker terminated unexpectedly".to_string())
        }
    }
}

/// Set or clear global Single-App Private Mode HWND lock (`None` or `<= 0` clears).
pub fn set_private_app_hwnd_rust(hwnd: Option<isize>) {
    let val = hwnd.filter(|&h| h > 0).unwrap_or(0);
    PRIVATE_APP_HWND.store(val, Ordering::Release);
}

/// Return the currently locked Single-App Private Mode HWND, or `None` when unlocked.
pub fn get_private_app_hwnd_rust() -> Option<isize> {
    let val = PRIVATE_APP_HWND.load(Ordering::Acquire);
    (val > 0).then_some(val)
}

/// Resolve effective Single-App Private Mode lock and reject any non-matching HWND fail-closed.
pub fn validate_private_uia_target(
    requested_hwnd: Option<isize>,
    explicit_private_hwnd: Option<isize>,
) -> Result<Option<isize>, String> {
    let locked = explicit_private_hwnd
        .filter(|&h| h > 0)
        .or_else(get_private_app_hwnd_rust);
    let Some(locked_hwnd) = locked else {
        return Ok(requested_hwnd);
    };
    if let Some(req_h) = requested_hwnd.filter(|&h| h > 0)
        && req_h != locked_hwnd
    {
        return Err(format!(
            "PermissionError: PRIVATE_MODE_HWND_MISMATCH: refused UIA read for hwnd={req_h} while Private Mode is locked to hwnd={locked_hwnd}"
        ));
    }
    Ok(Some(locked_hwnd))
}

/// Public Rust API so `screen_streamer` can extract UIA controls cleanly without Python round-trips.
pub fn extract_uia_tree_rust(
    hwnd: Option<isize>,
    timeout_ms: u64,
    max_controls: usize,
    max_depth: usize,
    origin_x: i32,
    origin_y: i32,
    frame_width: u32,
    frame_height: u32,
) -> Result<UiaSnapshot, String> {
    extract_uia_tree_with_privacy_rust(
        hwnd,
        timeout_ms,
        max_controls,
        max_depth,
        origin_x,
        origin_y,
        frame_width,
        frame_height,
        None,
        None,
    )
}

/// Public Rust API enforcing optional Single-App Private Mode HWND isolation and `--exclude-app`.
#[allow(clippy::too_many_arguments)]
pub fn extract_uia_tree_with_privacy_rust(
    hwnd: Option<isize>,
    timeout_ms: u64,
    max_controls: usize,
    max_depth: usize,
    origin_x: i32,
    origin_y: i32,
    frame_width: u32,
    frame_height: u32,
    private_app_hwnd: Option<isize>,
    exclude_apps: Option<&[String]>,
) -> Result<UiaSnapshot, String> {
    let eff_hwnd = validate_private_uia_target(hwnd, private_app_hwnd)?;
    let locked = private_app_hwnd
        .filter(|&h| h > 0)
        .or_else(get_private_app_hwnd_rust);
    if let Some(locked_hwnd) = locked {
        // When hwnd was None, also verify foreground window matches locked_hwnd unless explicitly locked to it.
        if hwnd.is_none() {
            let fg = win32_uia::query_window_meta_win32(None).hwnd;
            if fg != 0 && fg != locked_hwnd {
                // Target locked_hwnd directly if foreground differs or fail closed?
                // Keep targeting locked_hwnd so foreground switch never leaks another app's controls!
            }
        }
    }
    let eff_timeout = timeout_ms.clamp(10, 10_000);
    let eff_max_controls = max_controls.clamp(1, 2000);
    let eff_max_depth = max_depth.clamp(1, 32);
    let req = ExtractRequest {
        hwnd: eff_hwnd,
        timeout_ms: eff_timeout,
        max_controls: eff_max_controls,
        max_depth: eff_max_depth,
        origin_x,
        origin_y,
        frame_width,
        frame_height,
    };
    let fallback_meta = win32_uia::query_window_meta_win32(eff_hwnd);
    if let Some(locked_hwnd) = locked
        && fallback_meta.hwnd != 0
        && fallback_meta.hwnd != locked_hwnd
    {
        return Err(format!(
            "PermissionError: PRIVATE_MODE_HWND_MISMATCH: refused UIA read for hwnd={} while Private Mode is locked to hwnd={locked_hwnd}",
            fallback_meta.hwnd
        ));
    }
    let global_excludes;
    let eff_excludes = match exclude_apps {
        Some(list) => list,
        None => {
            global_excludes = crate::screen_streamer::get_exclude_apps_rust();
            &global_excludes
        }
    };
    if !eff_excludes.is_empty()
        && matches_exclude_pattern(&fallback_meta.process_name, &fallback_meta.title, eff_excludes)
    {
        return Ok(UiaSnapshot {
            hwnd: fallback_meta.hwnd,
            pid: fallback_meta.pid,
            process_name: fallback_meta.process_name,
            window_title: fallback_meta.title,
            dpi_scale: fallback_meta.dpi_scale,
            origin_x,
            origin_y,
            frame_width,
            frame_height,
            elapsed_ms: 0.0,
            timed_out: false,
            controls: Vec::new(),
            excluded_redacted: true,
        });
    }
    dispatch_worker_job(
        eff_timeout.saturating_add(75),
        |reply| WorkerJob::Extract { req, reply },
        || UiaSnapshot {
            hwnd: fallback_meta.hwnd,
            pid: fallback_meta.pid,
            process_name: fallback_meta.process_name,
            window_title: fallback_meta.title,
            dpi_scale: fallback_meta.dpi_scale,
            origin_x,
            origin_y,
            frame_width,
            frame_height,
            elapsed_ms: eff_timeout as f64,
            timed_out: true,
            controls: Vec::new(),
            excluded_redacted: false,
        },
        true,
    )
}

/// Public Rust API to query active or target window metadata.
pub fn query_active_window_info(hwnd: Option<isize>) -> ActiveWindowInfo {
    win32_uia::query_window_meta_win32(hwnd)
}

#[pyfunction]
#[pyo3(name = "set_private_app_hwnd", signature = (hwnd = None))]
fn set_private_app_hwnd_py(hwnd: Option<isize>) {
    set_private_app_hwnd_rust(hwnd);
}

#[pyfunction]
#[pyo3(name = "get_private_app_hwnd")]
fn get_private_app_hwnd_py() -> Option<isize> {
    get_private_app_hwnd_rust()
}

#[pyfunction]
#[pyo3(
    name = "extract_uia_tree",
    signature = (hwnd = None, timeout_ms = DEFAULT_UIA_TIMEOUT_MS, max_controls = DEFAULT_MAX_CONTROLS, max_depth = DEFAULT_MAX_DEPTH, origin_x = 0, origin_y = 0, frame_width = 0, frame_height = 0, private_app_hwnd = None, exclude_apps = None)
)]
#[allow(clippy::too_many_arguments)]
fn extract_uia_tree_py(
    py: Python<'_>,
    hwnd: Option<isize>,
    timeout_ms: u64,
    max_controls: usize,
    max_depth: usize,
    origin_x: i32,
    origin_y: i32,
    frame_width: u32,
    frame_height: u32,
    private_app_hwnd: Option<isize>,
    exclude_apps: Option<Vec<String>>,
) -> PyResult<UiaSnapshot> {
    py.detach(|| {
        extract_uia_tree_with_privacy_rust(
            hwnd,
            timeout_ms,
            max_controls,
            max_depth,
            origin_x,
            origin_y,
            frame_width,
            frame_height,
            private_app_hwnd,
            exclude_apps.as_deref(),
        )
    })
    .map_err(crate::error)
}

#[pyfunction]
#[pyo3(name = "get_active_window_info", signature = (hwnd = None))]
fn get_active_window_info_py(py: Python<'_>, hwnd: Option<isize>) -> ActiveWindowInfo {
    py.detach(|| query_active_window_info(hwnd))
}

#[pyfunction]
#[pyo3(name = "resolve_element_by_id", signature = (snapshot, id))]
fn resolve_element_by_id_py(
    py: Python<'_>,
    snapshot: &Bound<'_, PyAny>,
    id: u32,
) -> PyResult<Option<Py<PyAny>>> {
    if let Ok(snap) = snapshot.extract::<PyRef<'_, UiaSnapshot>>() {
        return snap
            .get_by_id(id)
            .map(|c| Py::new(py, c).map(|obj| obj.into_any()))
            .transpose();
    }
    let items_obj = if let Ok(attr) = snapshot.getattr("controls") {
        attr
    } else {
        snapshot.clone()
    };
    for item in items_obj.try_iter()? {
        let item = item?;
        if let Ok(ctrl) = item.extract::<PyRef<'_, UiaControl>>() {
            if ctrl.id == id {
                return Ok(Some(item.unbind()));
            }
            continue;
        }
        if let Ok(item_id) = item.getattr("id").and_then(|v| v.extract::<u32>())
            && item_id == id
        {
            return Ok(Some(item.unbind()));
        }
        if let Ok(dict) = item.cast::<PyDict>()
            && let Some(raw_id) = dict.get_item("id")?
            && raw_id.extract::<u32>()? == id
        {
            return Ok(Some(item.unbind()));
        }
    }
    Ok(None)
}

#[pyfunction]
#[pyo3(name = "refresh_element_bbox", signature = (runtime_id, hwnd = None, timeout_ms = DEFAULT_UIA_TIMEOUT_MS, private_app_hwnd = None))]
fn refresh_element_bbox_py(
    py: Python<'_>,
    runtime_id: Vec<i32>,
    hwnd: Option<isize>,
    timeout_ms: u64,
    private_app_hwnd: Option<isize>,
) -> PyResult<Option<(i32, i32, i32, i32)>> {
    let eff_hwnd = validate_private_uia_target(hwnd, private_app_hwnd).map_err(crate::error)?;
    let eff_timeout = timeout_ms.clamp(10, 10_000);
    py.detach(|| {
        dispatch_worker_job(
            eff_timeout.saturating_add(75),
            |reply| WorkerJob::RefreshBbox {
                runtime_id,
                hwnd: eff_hwnd,
                timeout_ms: eff_timeout,
                reply,
            },
            || None,
            true,
        )
    })
    .map_err(crate::error)
}

#[pyfunction]
#[pyo3(name = "element_from_point", signature = (x, y, timeout_ms = DEFAULT_UIA_TIMEOUT_MS))]
fn element_from_point_py(
    py: Python<'_>,
    x: i32,
    y: i32,
    timeout_ms: u64,
) -> PyResult<Option<Py<PyDict>>> {
    let eff_timeout = timeout_ms.clamp(10, 10_000);
    let info = py
        .detach(|| {
            dispatch_worker_job(
                eff_timeout.saturating_add(75),
                |reply| WorkerJob::ElementAtPoint {
                    x,
                    y,
                    timeout_ms: eff_timeout,
                    reply,
                },
                || None,
                true,
            )
        })
        .map_err(crate::error)?;

    let Some(el) = info else {
        return Ok(None);
    };
    let d = PyDict::new(py);
    d.set_item("hwnd", el.hwnd)?;
    d.set_item("pid", el.pid)?;
    d.set_item("process_name", el.process_name)?;
    d.set_item("window_title", el.window_title)?;
    d.set_item("runtime_id", el.runtime_id)?;
    d.set_item("control_name", el.name)?;
    d.set_item("control_type", el.control_type)?;
    d.set_item("automation_id", el.automation_id)?;
    d.set_item("class_name", el.class_name)?;
    d.set_item("bbox_screen", el.bbox_screen)?;
    d.set_item("is_enabled", el.is_enabled)?;
    d.set_item("is_password", el.is_password)?;
    d.set_item("supported_patterns", el.supported_patterns)?;
    Ok(Some(d.unbind()))
}

fn dict_get_or<T: for<'a, 'py> FromPyObject<'a, 'py>>(
    dict: &Bound<'_, PyDict>,
    key: &str,
    default: T,
) -> PyResult<T> {
    match dict.get_item(key)? {
        Some(val) => val.extract::<T>().map_err(Into::into),
        None => Ok(default),
    }
}

fn control_from_py_dict(dict: &Bound<'_, PyDict>) -> PyResult<UiaControl> {
    let id = dict_get_or::<u32>(dict, "id", 0)?;
    let hwnd = dict_get_or::<isize>(dict, "hwnd", 0)?;
    let runtime_id = dict_get_or::<Vec<i32>>(dict, "runtime_id", Vec::new())?;
    let name = dict_get_or::<String>(dict, "name", String::new())?;
    let control_type = dict_get_or::<String>(dict, "control_type", "Custom".to_string())?;
    let automation_id = dict_get_or::<String>(dict, "automation_id", String::new())?;
    let class_name = dict_get_or::<String>(dict, "class_name", String::new())?;
    let raw_val = match dict.get_item("value")? {
        Some(v) if !v.is_none() => Some(v.extract::<String>()?),
        _ => None,
    };
    let bbox_screen = dict_get_or::<(i32, i32, i32, i32)>(dict, "bbox_screen", (0, 0, 0, 0))?;
    let bbox_normalized =
        dict_get_or::<(f32, f32, f32, f32)>(dict, "bbox_normalized", (0.0, 0.0, 0.0, 0.0))?;
    let is_enabled = dict_get_or::<bool>(dict, "is_enabled", true)?;
    let is_offscreen = dict_get_or::<bool>(dict, "is_offscreen", false)?;
    let raw_is_pw = dict_get_or::<bool>(dict, "is_password", false)?;
    let supported_patterns = dict_get_or::<Vec<String>>(dict, "supported_patterns", Vec::new())?;
    let has_keyboard_focus = dict_get_or::<bool>(dict, "has_keyboard_focus", false)?;

    let (is_password, value) = apply_password_redaction(
        &name,
        &control_type,
        &automation_id,
        &class_name,
        raw_val,
        raw_is_pw,
        "",
    );

    Ok(UiaControl {
        id,
        hwnd,
        runtime_id,
        name,
        control_type,
        automation_id,
        class_name,
        value,
        bbox_screen,
        bbox_normalized,
        is_enabled,
        is_offscreen,
        is_password,
        supported_patterns,
        has_keyboard_focus,
    })
}

/// Extract a concrete `Vec<UiaControl>` from a `UiaSnapshot`, sequence of `UiaControl`, or dicts.
pub(crate) fn controls_from_py(controls: &Bound<'_, PyAny>) -> PyResult<Vec<UiaControl>> {
    if let Ok(snap) = controls.extract::<PyRef<'_, UiaSnapshot>>() {
        return Ok(snap.controls.clone());
    }
    let items_obj = if let Ok(attr) = controls.getattr("controls") {
        attr
    } else {
        controls.clone()
    };
    let mut parsed = Vec::new();
    for item in items_obj.try_iter()? {
        let item = item?;
        if let Ok(ctrl) = item.extract::<UiaControl>() {
            parsed.push(ctrl);
        } else if let Ok(dict) = item.cast::<PyDict>() {
            parsed.push(control_from_py_dict(dict)?);
        } else {
            return Err(pyo3::exceptions::PyTypeError::new_err(
                "controls items must be UiaControl instances or dicts",
            ));
        }
    }
    Ok(parsed)
}

#[pyfunction]
#[pyo3(name = "format_controls_table", signature = (controls))]
fn format_controls_table_py(controls: &Bound<'_, PyAny>) -> PyResult<String> {
    let parsed = controls_from_py(controls)?;
    Ok(format_controls_table_rust(&parsed))
}

#[pyfunction]
#[pyo3(
    name = "redact_control_fields",
    signature = (name, control_type, automation_id, class_name, value = None, is_password = false, window_title = "")
)]
fn redact_control_fields_py(
    py: Python<'_>,
    name: &str,
    control_type: &str,
    automation_id: &str,
    class_name: &str,
    value: Option<String>,
    is_password: bool,
    window_title: &str,
) -> PyResult<Py<PyDict>> {
    let (redacted_flag, scrubbed_val) = apply_password_redaction(
        name,
        control_type,
        automation_id,
        class_name,
        value,
        is_password,
        window_title,
    );
    let d = PyDict::new(py);
    d.set_item("is_password", redacted_flag)?;
    d.set_item("value", scrubbed_val)?;
    Ok(d.unbind())
}

pub fn register_submodule(parent: &Bound<'_, PyModule>) -> PyResult<()> {
    let sub = PyModule::new(parent.py(), "uia_tree")?;
    sub.add_class::<ActiveWindowInfo>()?;
    sub.add_class::<UiaControl>()?;
    sub.add_class::<UiaSnapshot>()?;
    sub.add_function(wrap_pyfunction!(extract_uia_tree_py, &sub)?)?;
    sub.add_function(wrap_pyfunction!(get_active_window_info_py, &sub)?)?;
    sub.add_function(wrap_pyfunction!(set_private_app_hwnd_py, &sub)?)?;
    sub.add_function(wrap_pyfunction!(get_private_app_hwnd_py, &sub)?)?;
    sub.add_function(wrap_pyfunction!(resolve_element_by_id_py, &sub)?)?;
    sub.add_function(wrap_pyfunction!(refresh_element_bbox_py, &sub)?)?;
    sub.add_function(wrap_pyfunction!(element_from_point_py, &sub)?)?;
    sub.add_function(wrap_pyfunction!(format_controls_table_py, &sub)?)?;
    sub.add_function(wrap_pyfunction!(redact_control_fields_py, &sub)?)?;
    parent.add_submodule(&sub)?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn password_and_credential_heuristics_redact_in_rust() {
        let (is_pw, val) = apply_password_redaction(
            "User Password",
            "Edit",
            "pwd",
            "Edit",
            Some("MySecret!".to_string()),
            true,
            "Sign in",
        );
        assert!(is_pw);
        assert_eq!(val.as_deref(), Some(REDACTED_VALUE));

        let (is_pw2, val2) = apply_password_redaction(
            "API Token",
            "Edit",
            "bearer_token_box",
            "TextBox",
            Some("secret-123".to_string()),
            false,
            "Settings",
        );
        assert!(is_pw2);
        assert_eq!(val2.as_deref(), Some(REDACTED_VALUE));

        let (is_pw3, val3) = apply_password_redaction(
            "Vault Note",
            "Edit",
            "note",
            "Edit",
            Some("vault secret".to_string()),
            false,
            "1Password",
        );
        assert!(is_pw3);
        assert_eq!(val3.as_deref(), Some(REDACTED_VALUE));

        let (is_pw4, val4) = apply_password_redaction(
            "Play",
            "Button",
            "play_btn",
            "Button",
            Some("Track 1".to_string()),
            false,
            "Spotify",
        );
        assert!(!is_pw4);
        assert_eq!(val4.as_deref(), Some("Track 1"));
    }

    #[test]
    fn normalize_bbox_roundtrip_within_one_pixel() {
        let screen = (412, 680, 444, 712);
        let norm = normalize_bbox(screen, 0, 0, 1920, 1080);
        let back = (
            (norm.0 * 1920.0).round() as i32,
            (norm.1 * 1080.0).round() as i32,
            (norm.2 * 1920.0).round() as i32,
            (norm.3 * 1080.0).round() as i32,
        );
        assert!((back.0 - screen.0).abs() <= 1);
        assert!((back.1 - screen.1).abs() <= 1);
        assert!((back.2 - screen.2).abs() <= 1);
        assert!((back.3 - screen.3).abs() <= 1);
    }

    #[test]
    fn format_controls_table_matches_compact_spec() {
        let c = UiaControl {
            id: 12,
            hwnd: 100,
            runtime_id: vec![42, 12],
            name: "Play".to_string(),
            control_type: "Button".to_string(),
            automation_id: "btn_play".to_string(),
            class_name: "Button".to_string(),
            value: None,
            bbox_screen: (412, 680, 444, 712),
            bbox_normalized: (0.21, 0.63, 0.23, 0.66),
            is_enabled: true,
            is_offscreen: false,
            is_password: false,
            supported_patterns: vec!["Invoke".to_string()],
            has_keyboard_focus: false,
        };
        assert_eq!(
            format_controls_table_rust(&[c]),
            "#12 [Button] \"Play\" patterns=[Invoke] bbox=(412,680,444,712)"
        );
    }

    #[test]
    fn private_mode_rejects_non_locked_hwnd() {
        set_private_app_hwnd_rust(Some(500));
        assert_eq!(get_private_app_hwnd_rust(), Some(500));
        assert_eq!(validate_private_uia_target(Some(500), None), Ok(Some(500)));
        assert_eq!(validate_private_uia_target(None, None), Ok(Some(500)));
        let err = validate_private_uia_target(Some(999), None).unwrap_err();
        assert!(err.contains("PRIVATE_MODE_HWND_MISMATCH"));
        set_private_app_hwnd_rust(None);
        assert_eq!(get_private_app_hwnd_rust(), None);
        assert_eq!(validate_private_uia_target(Some(999), None), Ok(Some(999)));
    }

    #[test]
    fn point_element_redacts_password_without_value_leak() {
        let info = build_point_element_info(
            504,
            1234,
            "chrome.exe".to_string(),
            "Sign in".to_string(),
            vec![42, 94],
            "Password".to_string(),
            "Edit".to_string(),
            "passwd".to_string(),
            "Edit".to_string(),
            (400, 600, 560, 640),
            true,
            false,
            vec!["Value".to_string()],
        );
        assert!(info.is_password);
        assert_eq!(info.name, "Password");
        assert_eq!(info.window_title, "Sign in");

        let benign = build_point_element_info(
            505,
            1234,
            "notepad.exe".to_string(),
            "Untitled - Notepad".to_string(),
            vec![42, 10],
            "Text Editor".to_string(),
            "Edit".to_string(),
            "RichEditD2DPT".to_string(),
            "RichEditD2DPT".to_string(),
            (10, 40, 800, 600),
            true,
            false,
            vec!["Value".to_string()],
        );
        assert!(!benign.is_password);
    }
}
