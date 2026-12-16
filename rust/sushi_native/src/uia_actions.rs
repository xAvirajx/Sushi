//! Safe background Windows UI Automation (`IUIAutomation`) pattern primitives.
//!
//! Invokes UIA control patterns directly on a dedicated MTA COM worker thread without moving or
//! hijacking the user's physical mouse cursor. Enforces bounded per-call timeouts and returns
//! structured error codes (`ElementNotFound`, `PatternUnsupported`, `ElementDisabled`, `Timeout`).

use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::{Mutex, mpsc};
use std::thread;
use std::time::{Duration, Instant};

use pyo3::prelude::*;
use pyo3::types::PyDict;

pub const DEFAULT_UIA_ACTION_TIMEOUT_MS: u64 = 1500;
const MAX_ORPHAN_ACTION_WORKERS: usize = 4;

pub const ERR_ELEMENT_NOT_FOUND: &str = "ElementNotFound";
pub const ERR_PATTERN_UNSUPPORTED: &str = "PatternUnsupported";
pub const ERR_ELEMENT_DISABLED: &str = "ElementDisabled";
pub const ERR_TIMEOUT: &str = "Timeout";

pub const ERROR_CODES: [&str; 4] = [
    ERR_ELEMENT_NOT_FOUND,
    ERR_PATTERN_UNSUPPORTED,
    ERR_ELEMENT_DISABLED,
    ERR_TIMEOUT,
];

/// Structured result returned to Python for every UIA background action primitive.
#[pyclass(name = "UiaActionResult", from_py_object)]
#[derive(Clone, Debug, PartialEq)]
pub struct UiaActionResult {
    #[pyo3(get)]
    pub ok: bool,
    #[pyo3(get)]
    pub action: String,
    #[pyo3(get)]
    pub error_code: Option<String>,
    #[pyo3(get)]
    pub message: String,
    #[pyo3(get)]
    pub state: Option<String>,
    #[pyo3(get)]
    pub elapsed_ms: f64,
}

impl UiaActionResult {
    pub fn success(
        action: &str,
        message: impl Into<String>,
        state: Option<String>,
        elapsed_ms: f64,
    ) -> Self {
        Self {
            ok: true,
            action: action.to_string(),
            error_code: None,
            message: message.into(),
            state,
            elapsed_ms,
        }
    }

    pub fn failure(
        action: &str,
        error_code: &str,
        message: impl Into<String>,
        elapsed_ms: f64,
    ) -> Self {
        Self {
            ok: false,
            action: action.to_string(),
            error_code: Some(error_code.to_string()),
            message: message.into(),
            state: None,
            elapsed_ms,
        }
    }
}

#[pymethods]
impl UiaActionResult {
    #[new]
    #[pyo3(signature = (ok, action, error_code = None, message = "", state = None, elapsed_ms = 0.0))]
    fn py_new(
        ok: bool,
        action: &str,
        error_code: Option<String>,
        message: &str,
        state: Option<String>,
        elapsed_ms: f64,
    ) -> Self {
        Self {
            ok,
            action: action.to_string(),
            error_code,
            message: message.to_string(),
            state,
            elapsed_ms,
        }
    }

    fn to_dict(&self, py: Python<'_>) -> PyResult<Py<PyDict>> {
        let d = PyDict::new(py);
        d.set_item("ok", self.ok)?;
        d.set_item("action", &self.action)?;
        d.set_item("error_code", &self.error_code)?;
        d.set_item("message", &self.message)?;
        d.set_item("state", &self.state)?;
        d.set_item("elapsed_ms", self.elapsed_ms)?;
        Ok(d.unbind())
    }

    fn __repr__(&self) -> String {
        format!(
            "UiaActionResult(ok={}, action={:?}, error_code={:?}, state={:?}, elapsed_ms={:.2})",
            self.ok, self.action, self.error_code, self.state, self.elapsed_ms
        )
    }
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub enum ScrollDirection {
    Up,
    Down,
    Left,
    Right,
}

impl ScrollDirection {
    pub fn parse(raw: &str) -> Result<Self, String> {
        match raw.trim().to_ascii_lowercase().as_str() {
            "up" => Ok(Self::Up),
            "down" => Ok(Self::Down),
            "left" => Ok(Self::Left),
            "right" => Ok(Self::Right),
            other => Err(format!(
                "ValueError: unsupported scroll direction '{other}' (expected up, down, left, right)"
            )),
        }
    }

    pub fn as_str(&self) -> &'static str {
        match self {
            Self::Up => "up",
            Self::Down => "down",
            Self::Left => "left",
            Self::Right => "right",
        }
    }
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub enum ExpandAction {
    Expand,
    Collapse,
    Toggle,
}

impl ExpandAction {
    pub fn parse(raw: &str) -> Result<Self, String> {
        match raw.trim().to_ascii_lowercase().as_str() {
            "expand" => Ok(Self::Expand),
            "collapse" => Ok(Self::Collapse),
            "toggle" => Ok(Self::Toggle),
            other => Err(format!(
                "ValueError: unsupported expand_collapse action '{other}' (expected expand, collapse, toggle)"
            )),
        }
    }
}

#[derive(Clone, Debug)]
pub struct TargetSelector {
    pub runtime_id: Vec<i32>,
    pub hwnd: Option<isize>,
    pub automation_id: Option<String>,
}

impl TargetSelector {
    pub fn has_lookup_key(&self) -> bool {
        !self.runtime_id.is_empty()
            || self
                .automation_id
                .as_deref()
                .is_some_and(|s| !s.trim().is_empty())
    }
}

#[derive(Clone, Debug)]
pub enum ActionOp {
    Invoke,
    SetValue { value: String },
    Toggle,
    Select,
    Scroll { direction: ScrollDirection, amount: u32 },
    ExpandCollapse { action: ExpandAction },
    Focus,
}

impl ActionOp {
    pub fn name(&self) -> &'static str {
        match self {
            Self::Invoke => "invoke",
            Self::SetValue { .. } => "set_value",
            Self::Toggle => "toggle",
            Self::Select => "select",
            Self::Scroll { .. } => "scroll",
            Self::ExpandCollapse { .. } => "expand_collapse",
            Self::Focus => "focus",
        }
    }
}

#[cfg(windows)]
mod win32_actions {
    use super::*;
    use core::ffi::c_void;
    use core::mem::ManuallyDrop;

    use windows::Win32::Foundation::HWND;
    use windows::Win32::System::Variant::{VARIANT, VARIANT_0, VARIANT_0_0, VARIANT_0_0_0, VT_BSTR};
    use windows::Win32::UI::Accessibility::*;
    use windows::Win32::UI::WindowsAndMessaging::{GetForegroundWindow, IsWindow};
    use windows::core::{BSTR, Interface};

    use crate::uia_tree::win32_uia::{
        ComScope, OwnedVariant, create_uia_automation, make_i32_safearray_variant,
    };

    const UIA_E_ELEMENTNOTAVAILABLE_HR: i32 = 0x8004_0201_u32 as i32;
    const UIA_E_TIMEOUT_HR: i32 = 0x8004_0204_u32 as i32;
    const RPC_E_CALL_CANCELED_HR: i32 = 0x8001_0002_u32 as i32;
    const WAIT_TIMEOUT_HR: i32 = 0x8007_0102_u32 as i32;

    fn make_bstr_variant(text: &str) -> OwnedVariant {
        let mut var = VARIANT::default();
        var.Anonymous = VARIANT_0 {
            Anonymous: ManuallyDrop::new(VARIANT_0_0 {
                vt: VT_BSTR,
                wReserved1: 0,
                wReserved2: 0,
                wReserved3: 0,
                Anonymous: VARIANT_0_0_0 {
                    bstrVal: ManuallyDrop::new(BSTR::from(text)),
                },
            }),
        };
        OwnedVariant(var)
    }

    fn map_hresult_code(hr: i32) -> &'static str {
        if hr == UIA_E_ELEMENTNOTAVAILABLE_HR {
            ERR_ELEMENT_NOT_FOUND
        } else if hr == UIA_E_TIMEOUT_HR || hr == RPC_E_CALL_CANCELED_HR || hr == WAIT_TIMEOUT_HR {
            ERR_TIMEOUT
        } else {
            ERR_PATTERN_UNSUPPORTED
        }
    }

    fn resolve_target_element(
        uia: &IUIAutomation,
        target: &TargetSelector,
    ) -> Result<IUIAutomationElement, (&'static str, String)> {
        if !target.has_lookup_key() {
            return Err((
                ERR_ELEMENT_NOT_FOUND,
                "Target missing runtime_id and automation_id.".to_string(),
            ));
        }

        // Validate explicit positive HWND before COM traversal.
        let explicit_hwnd = match target.hwnd {
            Some(h) if h <= 0 => {
                return Err((
                    ERR_ELEMENT_NOT_FOUND,
                    format!("Target window hwnd={h} is invalid."),
                ));
            }
            Some(h) => {
                let hwnd = HWND(h as *mut c_void);
                // SAFETY: Validating user-supplied HWND via Win32 IsWindow.
                if !unsafe { IsWindow(Some(hwnd)).as_bool() } {
                    return Err((
                        ERR_ELEMENT_NOT_FOUND,
                        format!("Target window hwnd={h} does not exist."),
                    ));
                }
                Some(hwnd)
            }
            None => None,
        };

        if !target.runtime_id.is_empty() {
            let rid_var = make_i32_safearray_variant(&target.runtime_id)
                .map_err(|e| (ERR_ELEMENT_NOT_FOUND, e))?;
            // SAFETY: Constructing UIA_RuntimeIdPropertyId condition and querying subtree/root.
            unsafe {
                let cond = uia
                    .CreatePropertyCondition(UIA_RuntimeIdPropertyId, &rid_var.0)
                    .map_err(|e| (ERR_ELEMENT_NOT_FOUND, format!("CreatePropertyCondition: {e}")))?;

                if let Some(hwnd) = explicit_hwnd
                    && let Ok(scope_el) = uia.ElementFromHandle(hwnd)
                    && let Ok(found) = scope_el.FindFirst(TreeScope_Subtree, &cond)
                {
                    return Ok(found);
                }

                if explicit_hwnd.is_none() {
                    let fg = GetForegroundWindow();
                    if !fg.0.is_null()
                        && IsWindow(Some(fg)).as_bool()
                        && let Ok(scope_el) = uia.ElementFromHandle(fg)
                        && let Ok(found) = scope_el.FindFirst(TreeScope_Subtree, &cond)
                    {
                        return Ok(found);
                    }
                    if let Ok(root) = uia.GetRootElement()
                        && let Ok(found) = root.FindFirst(TreeScope_Descendants, &cond)
                    {
                        return Ok(found);
                    }
                }
            }
        }

        if let Some(aid) = target
            .automation_id
            .as_deref()
            .map(str::trim)
            .filter(|s| !s.is_empty())
        {
            let scope_hwnd = explicit_hwnd.unwrap_or_else(|| unsafe { GetForegroundWindow() });
            if scope_hwnd.0.is_null() || !unsafe { IsWindow(Some(scope_hwnd)).as_bool() } {
                return Err((
                    ERR_ELEMENT_NOT_FOUND,
                    "No valid target window available for automation_id lookup.".to_string(),
                ));
            }
            let aid_var = make_bstr_variant(aid);
            // SAFETY: Constructing UIA_AutomationIdPropertyId condition within validated HWND subtree.
            unsafe {
                let cond = uia
                    .CreatePropertyCondition(UIA_AutomationIdPropertyId, &aid_var.0)
                    .map_err(|e| (ERR_ELEMENT_NOT_FOUND, format!("CreatePropertyCondition: {e}")))?;
                if let Ok(scope_el) = uia.ElementFromHandle(scope_hwnd)
                    && let Ok(found) = scope_el.FindFirst(TreeScope_Subtree, &cond)
                {
                    return Ok(found);
                }
            }
        }

        Err((
            ERR_ELEMENT_NOT_FOUND,
            "Target UIA control could not be located.".to_string(),
        ))
    }

    fn get_pattern<T: Interface>(
        el: &IUIAutomationElement,
        pattern_id: UIA_PATTERN_ID,
        pattern_name: &str,
    ) -> Result<T, (&'static str, String)> {
        // SAFETY: Querying COM UIA pattern interface on resolved IUIAutomationElement.
        let unk = unsafe { el.GetCurrentPattern(pattern_id) }.map_err(|e| {
            let code = map_hresult_code(e.code().0);
            if code == ERR_ELEMENT_NOT_FOUND || code == ERR_TIMEOUT {
                (code, format!("GetCurrentPattern({pattern_name}) failed: {e}"))
            } else {
                (
                    ERR_PATTERN_UNSUPPORTED,
                    format!("Control does not support {pattern_name}Pattern."),
                )
            }
        })?;
        unk.cast::<T>().map_err(|_| {
            (
                ERR_PATTERN_UNSUPPORTED,
                format!("Control does not support {pattern_name}Pattern."),
            )
        })
    }

    fn toggle_state_label(st: ToggleState) -> &'static str {
        if st == ToggleState_On {
            "On"
        } else if st == ToggleState_Off {
            "Off"
        } else {
            "Indeterminate"
        }
    }

    fn expand_state_label(st: ExpandCollapseState) -> &'static str {
        if st == ExpandCollapseState_Expanded {
            "Expanded"
        } else if st == ExpandCollapseState_Collapsed {
            "Collapsed"
        } else if st == ExpandCollapseState_PartiallyExpanded {
            "PartiallyExpanded"
        } else {
            "LeafNode"
        }
    }

    pub fn execute_uia_action_sync(
        target: TargetSelector,
        op: ActionOp,
        timeout_ms: u64,
    ) -> UiaActionResult {
        let started = Instant::now();
        let deadline = started + Duration::from_millis(timeout_ms);
        let action_name = op.name();
        let elapsed = || started.elapsed().as_secs_f64() * 1000.0;

        if !target.has_lookup_key() {
            return UiaActionResult::failure(
                action_name,
                ERR_ELEMENT_NOT_FOUND,
                "Target missing runtime_id and automation_id.",
                elapsed(),
            );
        }

        let _com = match ComScope::init_mta() {
            Ok(c) => c,
            Err(e) => {
                return UiaActionResult::failure(action_name, ERR_ELEMENT_NOT_FOUND, e, elapsed());
            }
        };
        let uia = match create_uia_automation(timeout_ms) {
            Ok(u) => u,
            Err(e) => {
                return UiaActionResult::failure(action_name, ERR_ELEMENT_NOT_FOUND, e, elapsed());
            }
        };

        if Instant::now() >= deadline {
            return UiaActionResult::failure(
                action_name,
                ERR_TIMEOUT,
                format!("UIA {action_name} exceeded {timeout_ms}ms before element lookup."),
                elapsed(),
            );
        }

        let el = match resolve_target_element(&uia, &target) {
            Ok(el) => el,
            Err((code, msg)) => {
                return UiaActionResult::failure(action_name, code, msg, elapsed());
            }
        };

        if Instant::now() >= deadline {
            return UiaActionResult::failure(
                action_name,
                ERR_TIMEOUT,
                format!("UIA {action_name} exceeded {timeout_ms}ms during element lookup."),
                elapsed(),
            );
        }

        // SAFETY: Querying CurrentIsEnabled on live UIA element inside MTA COM scope.
        let is_enabled = match unsafe { el.CurrentIsEnabled() } {
            Ok(b) => b.as_bool(),
            Err(e) => {
                return UiaActionResult::failure(
                    action_name,
                    map_hresult_code(e.code().0),
                    format!("CurrentIsEnabled failed: {e}"),
                    elapsed(),
                );
            }
        };
        if !is_enabled {
            return UiaActionResult::failure(
                action_name,
                ERR_ELEMENT_DISABLED,
                "Target UIA control is disabled.",
                elapsed(),
            );
        }

        match op {
            ActionOp::Invoke => {
                let pat: IUIAutomationInvokePattern =
                    match get_pattern(&el, UIA_InvokePatternId, "Invoke") {
                        Ok(p) => p,
                        Err((code, msg)) => {
                            return UiaActionResult::failure(action_name, code, msg, elapsed());
                        }
                    };
                // SAFETY: Calling UIA InvokePattern::Invoke on enabled control.
                match unsafe { pat.Invoke() } {
                    Ok(()) => UiaActionResult::success(
                        action_name,
                        "Invoked control via UIA InvokePattern.",
                        None,
                        elapsed(),
                    ),
                    Err(e) => UiaActionResult::failure(
                        action_name,
                        map_hresult_code(e.code().0),
                        format!("InvokePattern::Invoke failed: {e}"),
                        elapsed(),
                    ),
                }
            }
            ActionOp::SetValue { value } => {
                let pat: IUIAutomationValuePattern =
                    match get_pattern(&el, UIA_ValuePatternId, "Value") {
                        Ok(p) => p,
                        Err((code, msg)) => {
                            return UiaActionResult::failure(action_name, code, msg, elapsed());
                        }
                    };
                // SAFETY: Checking read-only property before setting value.
                if unsafe { pat.CurrentIsReadOnly() }.is_ok_and(|b| b.as_bool()) {
                    return UiaActionResult::failure(
                        action_name,
                        ERR_ELEMENT_DISABLED,
                        "Target ValuePattern control is read-only.",
                        elapsed(),
                    );
                }
                let bstr_val = BSTR::from(value.as_str());
                // SAFETY: Calling UIA ValuePattern::SetValue with owned BSTR.
                match unsafe { pat.SetValue(&bstr_val) } {
                    Ok(()) => UiaActionResult::success(
                        action_name,
                        format!("Set value ({} chars) via UIA ValuePattern.", value.len()),
                        None,
                        elapsed(),
                    ),
                    Err(e) => UiaActionResult::failure(
                        action_name,
                        map_hresult_code(e.code().0),
                        format!("ValuePattern::SetValue failed: {e}"),
                        elapsed(),
                    ),
                }
            }
            ActionOp::Toggle => {
                let pat: IUIAutomationTogglePattern =
                    match get_pattern(&el, UIA_TogglePatternId, "Toggle") {
                        Ok(p) => p,
                        Err((code, msg)) => {
                            return UiaActionResult::failure(action_name, code, msg, elapsed());
                        }
                    };
                // SAFETY: Calling UIA TogglePattern::Toggle on enabled control.
                if let Err(e) = unsafe { pat.Toggle() } {
                    return UiaActionResult::failure(
                        action_name,
                        map_hresult_code(e.code().0),
                        format!("TogglePattern::Toggle failed: {e}"),
                        elapsed(),
                    );
                }
                let state = unsafe { pat.CurrentToggleState() }
                    .ok()
                    .map(|s| toggle_state_label(s).to_string());
                UiaActionResult::success(
                    action_name,
                    "Toggled control via UIA TogglePattern.",
                    state,
                    elapsed(),
                )
            }
            ActionOp::Select => {
                let pat: IUIAutomationSelectionItemPattern =
                    match get_pattern(&el, UIA_SelectionItemPatternId, "SelectionItem") {
                        Ok(p) => p,
                        Err((code, msg)) => {
                            return UiaActionResult::failure(action_name, code, msg, elapsed());
                        }
                    };
                // SAFETY: Calling UIA SelectionItemPattern::Select on enabled control.
                if let Err(e) = unsafe { pat.Select() } {
                    return UiaActionResult::failure(
                        action_name,
                        map_hresult_code(e.code().0),
                        format!("SelectionItemPattern::Select failed: {e}"),
                        elapsed(),
                    );
                }
                let selected = unsafe { pat.CurrentIsSelected() }
                    .ok()
                    .map(|b| if b.as_bool() { "Selected" } else { "Unselected" }.to_string());
                UiaActionResult::success(
                    action_name,
                    "Selected item via UIA SelectionItemPattern.",
                    selected,
                    elapsed(),
                )
            }
            ActionOp::Scroll { direction, amount } => {
                let pat: IUIAutomationScrollPattern =
                    match get_pattern(&el, UIA_ScrollPatternId, "Scroll") {
                        Ok(p) => p,
                        Err((code, msg)) => {
                            return UiaActionResult::failure(action_name, code, msg, elapsed());
                        }
                    };
                let (h_amt, v_amt) = match direction {
                    ScrollDirection::Up => (ScrollAmount_NoAmount, ScrollAmount_SmallDecrement),
                    ScrollDirection::Down => (ScrollAmount_NoAmount, ScrollAmount_SmallIncrement),
                    ScrollDirection::Left => (ScrollAmount_SmallDecrement, ScrollAmount_NoAmount),
                    ScrollDirection::Right => (ScrollAmount_SmallIncrement, ScrollAmount_NoAmount),
                };
                let steps = amount.clamp(1, 50);
                for _ in 0..steps {
                    if Instant::now() >= deadline {
                        return UiaActionResult::failure(
                            action_name,
                            ERR_TIMEOUT,
                            format!("UIA scroll exceeded {timeout_ms}ms."),
                            elapsed(),
                        );
                    }
                    // SAFETY: Calling UIA ScrollPattern::Scroll on enabled control.
                    if let Err(e) = unsafe { pat.Scroll(h_amt, v_amt) } {
                        return UiaActionResult::failure(
                            action_name,
                            map_hresult_code(e.code().0),
                            format!("ScrollPattern::Scroll failed: {e}"),
                            elapsed(),
                        );
                    }
                }
                UiaActionResult::success(
                    action_name,
                    format!("Scrolled {} ({steps} steps) via UIA ScrollPattern.", direction.as_str()),
                    Some(direction.as_str().to_string()),
                    elapsed(),
                )
            }
            ActionOp::ExpandCollapse { action } => {
                let pat: IUIAutomationExpandCollapsePattern =
                    match get_pattern(&el, UIA_ExpandCollapsePatternId, "ExpandCollapse") {
                        Ok(p) => p,
                        Err((code, msg)) => {
                            return UiaActionResult::failure(action_name, code, msg, elapsed());
                        }
                    };
                // SAFETY: Reading CurrentExpandCollapseState before changing state.
                let cur_state = unsafe { pat.CurrentExpandCollapseState() }.ok();
                if cur_state == Some(ExpandCollapseState_LeafNode) {
                    return UiaActionResult::failure(
                        action_name,
                        ERR_PATTERN_UNSUPPORTED,
                        "Control is an ExpandCollapse LeafNode.",
                        elapsed(),
                    );
                }
                let do_expand = match action {
                    ExpandAction::Expand => true,
                    ExpandAction::Collapse => false,
                    ExpandAction::Toggle => !matches!(
                        cur_state,
                        Some(s) if s == ExpandCollapseState_Expanded || s == ExpandCollapseState_PartiallyExpanded
                    ),
                };
                let op_res = if do_expand {
                    // SAFETY: Calling Expand on ExpandCollapsePattern.
                    unsafe { pat.Expand() }
                } else {
                    // SAFETY: Calling Collapse on ExpandCollapsePattern.
                    unsafe { pat.Collapse() }
                };
                if let Err(e) = op_res {
                    return UiaActionResult::failure(
                        action_name,
                        map_hresult_code(e.code().0),
                        format!("ExpandCollapsePattern failed: {e}"),
                        elapsed(),
                    );
                }
                let final_state = unsafe { pat.CurrentExpandCollapseState() }
                    .ok()
                    .map(|s| expand_state_label(s).to_string());
                UiaActionResult::success(
                    action_name,
                    if do_expand {
                        "Expanded control via UIA ExpandCollapsePattern."
                    } else {
                        "Collapsed control via UIA ExpandCollapsePattern."
                    },
                    final_state,
                    elapsed(),
                )
            }
            ActionOp::Focus => {
                // SAFETY: Checking keyboard focusability and invoking SetFocus on live element.
                match unsafe { el.SetFocus() } {
                    Ok(()) => UiaActionResult::success(
                        action_name,
                        "Focused control via UIA SetFocus.",
                        Some("Focused".to_string()),
                        elapsed(),
                    ),
                    Err(e) => {
                        let focusable = unsafe { el.CurrentIsKeyboardFocusable() }
                            .is_ok_and(|b| b.as_bool());
                        let code = if !focusable {
                            ERR_PATTERN_UNSUPPORTED
                        } else {
                            map_hresult_code(e.code().0)
                        };
                        UiaActionResult::failure(
                            action_name,
                            code,
                            format!("UIA SetFocus failed: {e}"),
                            elapsed(),
                        )
                    }
                }
            }
        }
    }
}

#[cfg(not(windows))]
mod win32_actions {
    use super::*;

    pub fn execute_uia_action_sync(
        _target: TargetSelector,
        op: ActionOp,
        _timeout_ms: u64,
    ) -> UiaActionResult {
        UiaActionResult::failure(
            op.name(),
            ERR_ELEMENT_NOT_FOUND,
            "Windows UIA COM requires Windows.",
            0.0,
        )
    }
}

struct ActionJob {
    target: TargetSelector,
    op: ActionOp,
    timeout_ms: u64,
    reply: mpsc::SyncSender<UiaActionResult>,
}

struct ActionWorkerHandle {
    tx: mpsc::Sender<ActionJob>,
}

static ACTION_WORKER_SLOT: Mutex<Option<ActionWorkerHandle>> = Mutex::new(None);
static ORPHAN_ACTION_WORKERS: AtomicUsize = AtomicUsize::new(0);

fn spawn_action_worker() -> Result<ActionWorkerHandle, String> {
    let (tx, rx) = mpsc::channel::<ActionJob>();
    thread::Builder::new()
        .name("sushi-uia-actions-mta".to_string())
        .spawn(move || {
            while let Ok(job) = rx.recv() {
                let res = win32_actions::execute_uia_action_sync(
                    job.target,
                    job.op,
                    job.timeout_ms,
                );
                let _ = job.reply.send(res);
            }
        })
        .map_err(|e| format!("RuntimeError: Failed to spawn UIA action worker: {e}"))?;
    Ok(ActionWorkerHandle { tx })
}

fn dispatch_action_with_runner(
    target: TargetSelector,
    op: ActionOp,
    timeout_ms: u64,
    runner: impl FnOnce(mpsc::SyncSender<UiaActionResult>, ActionJob) -> Result<(), String>,
    on_timeout_detach: impl FnOnce(),
) -> UiaActionResult {
    let started = Instant::now();
    let eff_timeout = timeout_ms.clamp(10, 30_000);
    let action_name = op.name();
    let (reply_tx, reply_rx) = mpsc::sync_channel::<UiaActionResult>(1);
    let job = ActionJob {
        target,
        op,
        timeout_ms: eff_timeout,
        reply: reply_tx.clone(),
    };
    if let Err(err_msg) = runner(reply_tx, job) {
        return UiaActionResult::failure(
            action_name,
            ERR_ELEMENT_NOT_FOUND,
            err_msg,
            started.elapsed().as_secs_f64() * 1000.0,
        );
    }

    match reply_rx.recv_timeout(Duration::from_millis(eff_timeout)) {
        Ok(res) => res,
        Err(mpsc::RecvTimeoutError::Timeout) => {
            on_timeout_detach();
            UiaActionResult::failure(
                action_name,
                ERR_TIMEOUT,
                format!("UIA {action_name} timed out after {eff_timeout}ms."),
                started.elapsed().as_secs_f64() * 1000.0,
            )
        }
        Err(mpsc::RecvTimeoutError::Disconnected) => UiaActionResult::failure(
            action_name,
            ERR_ELEMENT_NOT_FOUND,
            "UIA action worker terminated unexpectedly.",
            started.elapsed().as_secs_f64() * 1000.0,
        ),
    }
}

pub fn run_uia_action_rust(
    target: TargetSelector,
    op: ActionOp,
    timeout_ms: u64,
) -> UiaActionResult {
    if !target.has_lookup_key() {
        return UiaActionResult::failure(
            op.name(),
            ERR_ELEMENT_NOT_FOUND,
            "Target missing runtime_id and automation_id.",
            0.0,
        );
    }
    dispatch_action_with_runner(
        target,
        op,
        timeout_ms,
        |_reply_tx, job| {
            let tx = {
                let mut guard = ACTION_WORKER_SLOT
                    .lock()
                    .map_err(|_| "UIA action worker mutex poisoned".to_string())?;
                if guard.is_none() {
                    if ORPHAN_ACTION_WORKERS.load(Ordering::Acquire) >= MAX_ORPHAN_ACTION_WORKERS {
                        return Err("UIA action worker pool saturated by wedged COM calls".to_string());
                    }
                    *guard = Some(spawn_action_worker()?);
                }
                guard.as_ref().expect("action worker initialized").tx.clone()
            };
            if tx.send(job).is_err() {
                if let Ok(mut guard) = ACTION_WORKER_SLOT.lock() {
                    *guard = None;
                }
                return Err("UIA action worker disconnected".to_string());
            }
            Ok(())
        },
        || {
            if let Ok(mut guard) = ACTION_WORKER_SLOT.lock()
                && guard.take().is_some()
            {
                ORPHAN_ACTION_WORKERS.fetch_add(1, Ordering::AcqRel);
            }
        },
    )
}

fn build_selector(
    runtime_id: Option<Vec<i32>>,
    hwnd: Option<isize>,
    automation_id: Option<String>,
) -> TargetSelector {
    TargetSelector {
        runtime_id: runtime_id.unwrap_or_default(),
        hwnd,
        automation_id,
    }
}

#[pyfunction]
#[pyo3(
    name = "uia_invoke",
    signature = (runtime_id = None, hwnd = None, automation_id = None, timeout_ms = DEFAULT_UIA_ACTION_TIMEOUT_MS)
)]
fn uia_invoke_py(
    py: Python<'_>,
    runtime_id: Option<Vec<i32>>,
    hwnd: Option<isize>,
    automation_id: Option<String>,
    timeout_ms: u64,
) -> UiaActionResult {
    let target = build_selector(runtime_id, hwnd, automation_id);
    py.detach(|| run_uia_action_rust(target, ActionOp::Invoke, timeout_ms))
}

#[pyfunction]
#[pyo3(
    name = "uia_set_value",
    signature = (runtime_id = None, value = "", hwnd = None, automation_id = None, timeout_ms = DEFAULT_UIA_ACTION_TIMEOUT_MS)
)]
fn uia_set_value_py(
    py: Python<'_>,
    runtime_id: Option<Vec<i32>>,
    value: &str,
    hwnd: Option<isize>,
    automation_id: Option<String>,
    timeout_ms: u64,
) -> UiaActionResult {
    let target = build_selector(runtime_id, hwnd, automation_id);
    let owned_value = value.to_string();
    py.detach(|| run_uia_action_rust(target, ActionOp::SetValue { value: owned_value }, timeout_ms))
}

#[pyfunction]
#[pyo3(
    name = "uia_toggle",
    signature = (runtime_id = None, hwnd = None, automation_id = None, timeout_ms = DEFAULT_UIA_ACTION_TIMEOUT_MS)
)]
fn uia_toggle_py(
    py: Python<'_>,
    runtime_id: Option<Vec<i32>>,
    hwnd: Option<isize>,
    automation_id: Option<String>,
    timeout_ms: u64,
) -> UiaActionResult {
    let target = build_selector(runtime_id, hwnd, automation_id);
    py.detach(|| run_uia_action_rust(target, ActionOp::Toggle, timeout_ms))
}

#[pyfunction]
#[pyo3(
    name = "uia_select",
    signature = (runtime_id = None, hwnd = None, automation_id = None, timeout_ms = DEFAULT_UIA_ACTION_TIMEOUT_MS)
)]
fn uia_select_py(
    py: Python<'_>,
    runtime_id: Option<Vec<i32>>,
    hwnd: Option<isize>,
    automation_id: Option<String>,
    timeout_ms: u64,
) -> UiaActionResult {
    let target = build_selector(runtime_id, hwnd, automation_id);
    py.detach(|| run_uia_action_rust(target, ActionOp::Select, timeout_ms))
}

#[pyfunction]
#[pyo3(
    name = "uia_scroll",
    signature = (runtime_id = None, direction = "down", amount = 1, hwnd = None, automation_id = None, timeout_ms = DEFAULT_UIA_ACTION_TIMEOUT_MS)
)]
fn uia_scroll_py(
    py: Python<'_>,
    runtime_id: Option<Vec<i32>>,
    direction: &str,
    amount: u32,
    hwnd: Option<isize>,
    automation_id: Option<String>,
    timeout_ms: u64,
) -> PyResult<UiaActionResult> {
    let dir = ScrollDirection::parse(direction).map_err(crate::error)?;
    let target = build_selector(runtime_id, hwnd, automation_id);
    Ok(py.detach(|| {
        run_uia_action_rust(
            target,
            ActionOp::Scroll {
                direction: dir,
                amount: amount.max(1),
            },
            timeout_ms,
        )
    }))
}

#[pyfunction]
#[pyo3(
    name = "uia_expand_collapse",
    signature = (runtime_id = None, action = "toggle", hwnd = None, automation_id = None, timeout_ms = DEFAULT_UIA_ACTION_TIMEOUT_MS)
)]
fn uia_expand_collapse_py(
    py: Python<'_>,
    runtime_id: Option<Vec<i32>>,
    action: &str,
    hwnd: Option<isize>,
    automation_id: Option<String>,
    timeout_ms: u64,
) -> PyResult<UiaActionResult> {
    let parsed_action = ExpandAction::parse(action).map_err(crate::error)?;
    let target = build_selector(runtime_id, hwnd, automation_id);
    Ok(py.detach(|| {
        run_uia_action_rust(
            target,
            ActionOp::ExpandCollapse {
                action: parsed_action,
            },
            timeout_ms,
        )
    }))
}

#[pyfunction]
#[pyo3(
    name = "uia_focus",
    signature = (runtime_id = None, hwnd = None, automation_id = None, timeout_ms = DEFAULT_UIA_ACTION_TIMEOUT_MS)
)]
fn uia_focus_py(
    py: Python<'_>,
    runtime_id: Option<Vec<i32>>,
    hwnd: Option<isize>,
    automation_id: Option<String>,
    timeout_ms: u64,
) -> UiaActionResult {
    let target = build_selector(runtime_id, hwnd, automation_id);
    py.detach(|| run_uia_action_rust(target, ActionOp::Focus, timeout_ms))
}

pub fn register_submodule(parent: &Bound<'_, PyModule>) -> PyResult<()> {
    let sub = PyModule::new(parent.py(), "uia_actions")?;
    sub.add_class::<UiaActionResult>()?;
    sub.add("ERROR_CODES", ERROR_CODES.to_vec())?;
    sub.add("DEFAULT_TIMEOUT_MS", DEFAULT_UIA_ACTION_TIMEOUT_MS)?;
    sub.add_function(wrap_pyfunction!(uia_invoke_py, &sub)?)?;
    sub.add_function(wrap_pyfunction!(uia_set_value_py, &sub)?)?;
    sub.add_function(wrap_pyfunction!(uia_toggle_py, &sub)?)?;
    sub.add_function(wrap_pyfunction!(uia_select_py, &sub)?)?;
    sub.add_function(wrap_pyfunction!(uia_scroll_py, &sub)?)?;
    sub.add_function(wrap_pyfunction!(uia_expand_collapse_py, &sub)?)?;
    sub.add_function(wrap_pyfunction!(uia_focus_py, &sub)?)?;
    parent.add_submodule(&sub)?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::atomic::AtomicBool;
    use std::sync::Arc;

    #[test]
    fn timeout_enforcement_returns_timeout_and_detaches() {
        let detached = Arc::new(AtomicBool::new(false));
        let detached_flag = Arc::clone(&detached);
        let res = dispatch_action_with_runner(
            TargetSelector {
                runtime_id: vec![1, 2],
                hwnd: None,
                automation_id: None,
            },
            ActionOp::Invoke,
            25,
            |_reply_tx, job| {
                thread::spawn(move || {
                    thread::sleep(Duration::from_millis(120));
                    let _ = job.reply.send(UiaActionResult::success(
                        "invoke",
                        "late",
                        None,
                        120.0,
                    ));
                });
                Ok(())
            },
            move || detached_flag.store(true, Ordering::Release),
        );
        assert!(!res.ok);
        assert_eq!(res.error_code.as_deref(), Some(ERR_TIMEOUT));
        assert!(detached.load(Ordering::Acquire));
    }

    #[test]
    fn validates_scroll_and_expand_arguments() {
        assert_eq!(ScrollDirection::parse("DOWN"), Ok(ScrollDirection::Down));
        assert!(ScrollDirection::parse("sideways").is_err());
        assert_eq!(ExpandAction::parse("Expand"), Ok(ExpandAction::Expand));
        assert!(ExpandAction::parse("destroy").is_err());
    }

    #[test]
    fn empty_target_returns_element_not_found() {
        let res = run_uia_action_rust(
            TargetSelector {
                runtime_id: vec![],
                hwnd: None,
                automation_id: None,
            },
            ActionOp::Invoke,
            50,
        );
        assert!(!res.ok);
        assert_eq!(res.error_code.as_deref(), Some(ERR_ELEMENT_NOT_FOUND));
    }

    #[cfg(windows)]
    #[test]
    fn real_win32_uia_patterns_and_error_codes_without_cursor_move() {
        use core::ffi::c_void;
        use std::sync::atomic::AtomicBool;
        use windows::Win32::Foundation::{HWND, LPARAM, LRESULT, POINT, WPARAM};
        use windows::Win32::System::LibraryLoader::GetModuleHandleW;
        use windows::Win32::UI::WindowsAndMessaging::*;
        use windows::core::PCWSTR;

        unsafe extern "system" fn wndproc(
            hwnd: HWND,
            msg: u32,
            wparam: WPARAM,
            lparam: LPARAM,
        ) -> LRESULT {
            unsafe { DefWindowProcW(hwnd, msg, wparam, lparam) }
        }

        fn to_wide(s: &str) -> Vec<u16> {
            s.encode_utf16().chain(std::iter::once(0)).collect()
        }

        let (ready_tx, ready_rx) = mpsc::sync_channel::<isize>(1);
        let stop_flag = Arc::new(AtomicBool::new(false));
        let stop_clone = Arc::clone(&stop_flag);
        let handle = thread::spawn(move || unsafe {
            let class_name = to_wide("SushiUiaActionTestWin");
            let hinst = GetModuleHandleW(None).unwrap_or_default();
            let wc = WNDCLASSEXW {
                cbSize: std::mem::size_of::<WNDCLASSEXW>() as u32,
                lpfnWndProc: Some(wndproc),
                hInstance: hinst.into(),
                lpszClassName: PCWSTR(class_name.as_ptr()),
                ..Default::default()
            };
            let _ = RegisterClassExW(&wc);
            let title = to_wide("SushiUiaActionTest");
            let hwnd = CreateWindowExW(
                WS_EX_LAYERED | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE | WS_EX_TRANSPARENT,
                PCWSTR(class_name.as_ptr()),
                PCWSTR(title.as_ptr()),
                WS_POPUP | WS_VISIBLE,
                10,
                10,
                280,
                180,
                None,
                None,
                Some(hinst.into()),
                None,
            );
            let Ok(hwnd) = hwnd else {
                let _ = ready_tx.send(0);
                return;
            };
            let _ = SetLayeredWindowAttributes(hwnd, Default::default(), 1, LWA_ALPHA);

            let btn_cls = to_wide("BUTTON");
            let btn_txt = to_wide("ClickMe");
            let btn_disabled_txt = to_wide("DisabledBtn");
            let chk_txt = to_wide("CheckMe");
            let edit_cls = to_wide("EDIT");
            let edit_txt = to_wide("");

            let _btn = CreateWindowExW(
                WINDOW_EX_STYLE(0),
                PCWSTR(btn_cls.as_ptr()),
                PCWSTR(btn_txt.as_ptr()),
                WS_CHILD | WS_VISIBLE | WINDOW_STYLE(BS_PUSHBUTTON as u32),
                10,
                10,
                100,
                30,
                Some(hwnd),
                Some(HMENU(1001 as *mut c_void)),
                Some(hinst.into()),
                None,
            );
            let _btn_dis = CreateWindowExW(
                WINDOW_EX_STYLE(0),
                PCWSTR(btn_cls.as_ptr()),
                PCWSTR(btn_disabled_txt.as_ptr()),
                WS_CHILD | WS_VISIBLE | WS_DISABLED | WINDOW_STYLE(BS_PUSHBUTTON as u32),
                120,
                10,
                100,
                30,
                Some(hwnd),
                Some(HMENU(1002 as *mut c_void)),
                Some(hinst.into()),
                None,
            );
            let _chk = CreateWindowExW(
                WINDOW_EX_STYLE(0),
                PCWSTR(btn_cls.as_ptr()),
                PCWSTR(chk_txt.as_ptr()),
                WS_CHILD | WS_VISIBLE | WINDOW_STYLE(BS_AUTOCHECKBOX as u32),
                10,
                50,
                120,
                30,
                Some(hwnd),
                Some(HMENU(1003 as *mut c_void)),
                Some(hinst.into()),
                None,
            );
            let _edit = CreateWindowExW(
                WINDOW_EX_STYLE(0),
                PCWSTR(edit_cls.as_ptr()),
                PCWSTR(edit_txt.as_ptr()),
                WS_CHILD | WS_VISIBLE,
                10,
                90,
                200,
                30,
                Some(hwnd),
                Some(HMENU(1004 as *mut c_void)),
                Some(hinst.into()),
                None,
            );

            let _ = ShowWindow(hwnd, SW_SHOWNOACTIVATE);
            let _ = ready_tx.send(hwnd.0 as isize);

            let mut msg = MSG::default();
            while !stop_clone.load(Ordering::Acquire) {
                while PeekMessageW(&mut msg, None, 0, 0, PM_REMOVE).as_bool() {
                    if msg.message == WM_QUIT {
                        let _ = DestroyWindow(hwnd);
                        return;
                    }
                    let _ = TranslateMessage(&msg);
                    DispatchMessageW(&msg);
                }
                thread::sleep(Duration::from_millis(5));
            }
            let _ = DestroyWindow(hwnd);
        });

        let hwnd_val = ready_rx.recv().unwrap_or(0);
        assert!(hwnd_val != 0, "Failed to create test HWND");

        let mut cursor_before = POINT::default();
        unsafe {
            let _ = GetCursorPos(&mut cursor_before);
        }

        // Verify UIA extraction sees controls with runtime_id & automation_id ("1001"..."1004").
        let snap = crate::uia_tree::extract_uia_tree_rust(
            Some(hwnd_val),
            1000,
            50,
            6,
            0,
            0,
            280,
            180,
        )
        .expect("extract_uia_tree_rust");
        let invoke_ctrl = snap.controls.iter().find(|c| c.name == "ClickMe");
        if let Some(ctrl) = invoke_ctrl {
            // Invoke via runtime_id
            let res = run_uia_action_rust(
                TargetSelector {
                    runtime_id: ctrl.runtime_id.clone(),
                    hwnd: Some(hwnd_val),
                    automation_id: None,
                },
                ActionOp::Invoke,
                1000,
            );
            assert!(res.ok, "uia_invoke failed: {res:?}");

            // Toggle on push button -> PatternUnsupported
            let unsupported = run_uia_action_rust(
                TargetSelector {
                    runtime_id: ctrl.runtime_id.clone(),
                    hwnd: Some(hwnd_val),
                    automation_id: None,
                },
                ActionOp::Toggle,
                1000,
            );
            assert!(!unsupported.ok);
            assert_eq!(unsupported.error_code.as_deref(), Some(ERR_PATTERN_UNSUPPORTED));
        }

        // Disabled button (automation_id = "1002" in Win32 standard controls)
        let dis_res = run_uia_action_rust(
            TargetSelector {
                runtime_id: vec![],
                hwnd: Some(hwnd_val),
                automation_id: Some("1002".to_string()),
            },
            ActionOp::Invoke,
            1000,
        );
        assert!(!dis_res.ok);
        assert_eq!(dis_res.error_code.as_deref(), Some(ERR_ELEMENT_DISABLED));

        // CheckBox toggle via automation_id = "1003"
        let tog_res = run_uia_action_rust(
            TargetSelector {
                runtime_id: vec![],
                hwnd: Some(hwnd_val),
                automation_id: Some("1003".to_string()),
            },
            ActionOp::Toggle,
            1000,
        );
        assert!(tog_res.ok, "uia_toggle failed: {tog_res:?}");
        assert_eq!(tog_res.state.as_deref(), Some("On"));

        // Edit box ValuePattern::SetValue via automation_id = "1004"
        let val_res = run_uia_action_rust(
            TargetSelector {
                runtime_id: vec![],
                hwnd: Some(hwnd_val),
                automation_id: Some("1004".to_string()),
            },
            ActionOp::SetValue {
                value: "Stage15 Background".to_string(),
            },
            1000,
        );
        assert!(val_res.ok, "uia_set_value failed: {val_res:?}");

        let mut cursor_after = POINT::default();
        unsafe {
            let _ = GetCursorPos(&mut cursor_after);
        }
        assert_eq!(
            (cursor_before.x, cursor_before.y),
            (cursor_after.x, cursor_after.y),
            "Background UIA actions must NOT move physical cursor"
        );

        stop_flag.store(true, Ordering::Release);
        let _ = handle.join();
    }
}
