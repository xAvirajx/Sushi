//! Native Windows UI Automation (UIA) server-side fragment provider for `Sushi Pill`.
//!
//! Keeps `WS_EX_NOACTIVATE` and `WDA_EXCLUDEFROMCAPTURE` untouched while exposing every
//! painted Pill chip as a real UIA `Button` (with `IToggleProvider` on toggle chips)
//! synchronized from `_Win32PillBackend._render_pill_ui`.

use std::collections::HashSet;

use pyo3::prelude::*;

pub const WM_GETOBJECT_MSG: u32 = 0x003D;
pub const WM_COMMAND_MSG: u32 = 0x0111;
pub const WM_APP_PILL_FOCUS_CHIP: u32 = 0x8014;
pub const UIA_ROOT_OBJECT_ID: i32 = -25;
pub const DEFAULT_PILL_NAME: &str = "Sushi Pill";
pub const WDA_EXCLUDEFROMCAPTURE_FLAG: u32 = 0x0000_0011;

#[pyclass(name = "PillChipSpec", from_py_object)]
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct PillChipSpec {
    #[pyo3(get, set)]
    pub chip_id: String,
    #[pyo3(get, set)]
    pub automation_id: String,
    #[pyo3(get, set)]
    pub name: String,
    #[pyo3(get, set)]
    pub help_text: String,
    #[pyo3(get, set)]
    pub command_id: u32,
    #[pyo3(get, set)]
    pub rect_client: (i32, i32, i32, i32),
    #[pyo3(get, set)]
    pub is_enabled: bool,
    #[pyo3(get, set)]
    pub is_toggle: bool,
    #[pyo3(get, set)]
    pub toggle_state: bool,
    #[pyo3(get, set)]
    pub has_keyboard_focus: bool,
}

#[pymethods]
impl PillChipSpec {
    #[new]
    #[pyo3(signature = (
        chip_id,
        automation_id,
        name,
        help_text,
        command_id,
        rect_client,
        is_enabled = true,
        is_toggle = false,
        toggle_state = false,
        has_keyboard_focus = false
    ))]
    pub fn new(
        chip_id: String,
        automation_id: String,
        name: String,
        help_text: String,
        command_id: u32,
        rect_client: (i32, i32, i32, i32),
        is_enabled: bool,
        is_toggle: bool,
        toggle_state: bool,
        has_keyboard_focus: bool,
    ) -> Self {
        Self {
            chip_id,
            automation_id,
            name,
            help_text,
            command_id,
            rect_client,
            is_enabled,
            is_toggle,
            toggle_state,
            has_keyboard_focus,
        }
    }
}

#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct PillChipDiff {
    pub structure_changed: bool,
    pub removed_ids: Vec<String>,
    pub changed_name: Vec<(String, String, String)>,
    pub changed_help: Vec<(String, String, String)>,
    pub changed_enabled: Vec<(String, bool, bool)>,
    pub changed_toggle: Vec<(String, bool, bool)>,
    pub changed_focus: Vec<(String, bool, bool)>,
}

/// Match `WM_GETOBJECT`'s `lParam` against `UiaRootObjectId` (`-25`), handling both
/// sign-extended and zero-extended 32-bit values on 64-bit Windows.
#[inline]
pub fn is_uia_root_object_lparam(lparam: isize) -> bool {
    (lparam as i32) == UIA_ROOT_OBJECT_ID
}

/// Assign a stable positive runtime ID suffix per chip for `UiaAppendRuntimeId`.
pub fn chip_runtime_suffix(chip_id: &str) -> i32 {
    match chip_id {
        "focus" => 1,
        "undo" => 2,
        "type" => 3,
        "voice" => 4,
        "circle" => 5,
        "mode" => 6,
        "private" => 7,
        "stop" => 8,
        other => {
            // Deterministic FNV-1a hash folded into [100, i32::MAX].
            let mut h: u32 = 0x811c_9dc5;
            for b in other.bytes() {
                h ^= u32::from(b);
                h = h.wrapping_mul(0x0100_0193);
            }
            ((h & 0x3FFF_FFFF) as i32).saturating_add(100)
        }
    }
}

/// Locate the index of the chip containing client coordinate `(cx, cy)`.
pub fn find_chip_at_point(chips: &[PillChipSpec], cx: i32, cy: i32) -> Option<usize> {
    chips.iter().position(|c| {
        let (x1, y1, x2, y2) = c.rect_client;
        cx >= x1 && cx <= x2 && cy >= y1 && cy <= y2
    })
}

/// Compute minimal UIA diff between old and new chip snapshots to prevent event storms.
pub fn compute_chip_diff(old: &[PillChipSpec], new: &[PillChipSpec]) -> PillChipDiff {
    let mut diff = PillChipDiff::default();
    let old_ids: Vec<&str> = old.iter().map(|c| c.chip_id.as_str()).collect();
    let new_ids: Vec<&str> = new.iter().map(|c| c.chip_id.as_str()).collect();
    diff.structure_changed = old_ids != new_ids;

    let new_set: HashSet<&str> = new_ids.iter().copied().collect();
    for o in old {
        if !new_set.contains(o.chip_id.as_str()) {
            diff.removed_ids.push(o.chip_id.clone());
            continue;
        }
        if let Some(n) = new.iter().find(|c| c.chip_id == o.chip_id) {
            if o.name != n.name {
                diff.changed_name
                    .push((o.chip_id.clone(), o.name.clone(), n.name.clone()));
            }
            if o.help_text != n.help_text {
                diff.changed_help.push((
                    o.chip_id.clone(),
                    o.help_text.clone(),
                    n.help_text.clone(),
                ));
            }
            if o.is_enabled != n.is_enabled {
                diff.changed_enabled
                    .push((o.chip_id.clone(), o.is_enabled, n.is_enabled));
            }
            if o.is_toggle == n.is_toggle && o.is_toggle && o.toggle_state != n.toggle_state {
                diff.changed_toggle
                    .push((o.chip_id.clone(), o.toggle_state, n.toggle_state));
            }
            if o.has_keyboard_focus != n.has_keyboard_focus {
                diff.changed_focus.push((
                    o.chip_id.clone(),
                    o.has_keyboard_focus,
                    n.has_keyboard_focus,
                ));
            }
        }
    }
    diff
}

#[cfg(windows)]
#[allow(non_upper_case_globals)]
mod win_provider {
    use super::*;
    use core::ffi::c_void;
    use std::collections::HashMap;
    use std::sync::atomic::{AtomicBool, Ordering};
    use std::sync::{Arc, LazyLock, Mutex};

    use windows::Win32::Foundation::{HWND, LPARAM, POINT, RECT, VARIANT_BOOL, WPARAM};
    use windows::Win32::Graphics::Gdi::{ClientToScreen, ScreenToClient};
    use windows::Win32::System::Com::SAFEARRAY;
    use windows::Win32::System::Ole::{
        SafeArrayAccessData, SafeArrayCreateVector, SafeArrayDestroy, SafeArrayUnaccessData,
    };
    use windows::Win32::System::Variant::{
        VARIANT, VARIANT_0, VARIANT_0_0, VARIANT_0_0_0, VT_BOOL, VT_BSTR, VT_I4, VariantClear,
    };
    use windows::Win32::UI::Accessibility::*;
    use windows::Win32::UI::WindowsAndMessaging::{
        GetClientRect, GetWindowDisplayAffinity, GetWindowRect, IsWindow, PostMessageW,
    };
    use windows_core::{BSTR, Error, HRESULT, IUnknown, Interface, Result as WinResult, implement};

    const UIA_E_ELEMENTNOTENABLED: i32 = 0x8004_0200_u32 as i32;
    const UIA_E_ELEMENTNOTAVAILABLE: i32 = 0x8004_0201_u32 as i32;

    struct OwnedVariant(VARIANT);

    impl OwnedVariant {
        fn bool_val(v: bool) -> Self {
            Self(variant_bool(v))
        }

        fn i4_val(v: i32) -> Self {
            Self(variant_i4(v))
        }

        fn bstr_val(v: &str) -> Self {
            Self(variant_bstr(v))
        }
    }

    impl Drop for OwnedVariant {
        fn drop(&mut self) {
            // SAFETY: Releases owned BSTR/SAFEARRAY/IUnknown inside VARIANT.
            unsafe {
                let _ = VariantClear(&mut self.0);
            }
        }
    }

    #[inline]
    fn com_null<T>() -> WinResult<T> {
        Err(Error::empty())
    }

    fn variant_bool(v: bool) -> VARIANT {
        let mut var = VARIANT::default();
        var.Anonymous = VARIANT_0 {
            Anonymous: core::mem::ManuallyDrop::new(VARIANT_0_0 {
                vt: VT_BOOL,
                wReserved1: 0,
                wReserved2: 0,
                wReserved3: 0,
                Anonymous: VARIANT_0_0_0 {
                    boolVal: VARIANT_BOOL::from(v),
                },
            }),
        };
        var
    }

    fn variant_i4(v: i32) -> VARIANT {
        let mut var = VARIANT::default();
        var.Anonymous = VARIANT_0 {
            Anonymous: core::mem::ManuallyDrop::new(VARIANT_0_0 {
                vt: VT_I4,
                wReserved1: 0,
                wReserved2: 0,
                wReserved3: 0,
                Anonymous: VARIANT_0_0_0 { lVal: v },
            }),
        };
        var
    }

    fn variant_bstr(s: &str) -> VARIANT {
        let mut var = VARIANT::default();
        var.Anonymous = VARIANT_0 {
            Anonymous: core::mem::ManuallyDrop::new(VARIANT_0_0 {
                vt: VT_BSTR,
                wReserved1: 0,
                wReserved2: 0,
                wReserved3: 0,
                Anonymous: VARIANT_0_0_0 {
                    bstrVal: core::mem::ManuallyDrop::new(BSTR::from(s)),
                },
            }),
        };
        var
    }

    fn make_child_runtime_id(hwnd: isize, chip_id: &str) -> WinResult<*mut SAFEARRAY> {
        let items: [i32; 3] = [
            UiaAppendRuntimeId as i32,
            (hwnd as u64 & 0xFFFF_FFFF) as i32,
            chip_runtime_suffix(chip_id),
        ];
        // SAFETY: Creating 1D VT_I4 SAFEARRAY and populating it inside SafeArrayAccessData.
        unsafe {
            let psa = SafeArrayCreateVector(VT_I4, 0, items.len() as u32);
            if psa.is_null() {
                return Err(Error::from_hresult(HRESULT(0x8007_000E_u32 as i32)));
            }
            let mut ptr: *mut c_void = core::ptr::null_mut();
            if let Err(e) = SafeArrayAccessData(psa, &mut ptr) {
                let _ = SafeArrayDestroy(psa);
                return Err(e);
            }
            if ptr.is_null() {
                let _ = SafeArrayUnaccessData(psa);
                let _ = SafeArrayDestroy(psa);
                return Err(Error::from_hresult(HRESULT(0x8000_4005_u32 as i32)));
            }
            core::ptr::copy_nonoverlapping(items.as_ptr(), ptr as *mut i32, items.len());
            let _ = SafeArrayUnaccessData(psa);
            Ok(psa)
        }
    }

    /// Wrapper asserting `Send + Sync` exclusively for our own in-process Rust
    /// `#[implement]` providers (`PillRootProvider` / `PillChipProvider`), never foreign
    /// apartment-bound COM proxies.
    struct SendOwnProvider<T>(T);
    // SAFETY: Stored values are exclusively `Send + Sync` Rust COM objects whose
    // state lives behind `Mutex`/`AtomicBool` and whose refcount is atomic.
    unsafe impl<T> Send for SendOwnProvider<T> {}
    // SAFETY: Same invariant as `Send` above.
    unsafe impl<T> Sync for SendOwnProvider<T> {}

    struct PillUiaInner {
        chips: Vec<PillChipSpec>,
        focused_chip_id: Option<String>,
        root_provider: Option<SendOwnProvider<IRawElementProviderFragmentRoot>>,
        chip_providers: HashMap<String, SendOwnProvider<IRawElementProviderFragment>>,
    }

    struct PillUiaShared {
        hwnd: isize,
        alive: AtomicBool,
        visible: AtomicBool,
        root_name: Mutex<String>,
        inner: Mutex<PillUiaInner>,
    }

    impl PillUiaShared {
        fn hwnd(&self) -> HWND {
            HWND(self.hwnd as *mut c_void)
        }

        fn is_live_window(&self) -> bool {
            self.alive.load(Ordering::Acquire)
                && self.hwnd != 0
                // SAFETY: Validating cached HWND before Win32 calls.
                && unsafe { IsWindow(Some(self.hwnd())).as_bool() }
        }

        fn get_or_create_chip_provider(
            self: &Arc<Self>,
            inner: &mut PillUiaInner,
            chip_id: &str,
        ) -> IRawElementProviderFragment {
            if let Some(existing) = inner.chip_providers.get(chip_id) {
                return existing.0.clone();
            }
            let frag: IRawElementProviderFragment = PillChipProvider {
                shared: Arc::clone(self),
                chip_id: chip_id.to_string(),
            }
            .into();
            inner
                .chip_providers
                .insert(chip_id.to_string(), SendOwnProvider(frag.clone()));
            frag
        }

        fn root_fragment(&self) -> Option<IRawElementProviderFragmentRoot> {
            let guard = self.inner.lock().ok()?;
            guard.root_provider.as_ref().map(|r| r.0.clone())
        }

        fn chip_fragment(&self, chip_id: &str) -> Option<IRawElementProviderFragment> {
            let guard = self.inner.lock().ok()?;
            guard.chip_providers.get(chip_id).map(|f| f.0.clone())
        }
    }

    #[implement(
        IRawElementProviderSimple,
        IRawElementProviderFragment,
        IRawElementProviderFragmentRoot
    )]
    struct PillRootProvider {
        shared: Arc<PillUiaShared>,
    }

    impl IRawElementProviderSimple_Impl for PillRootProvider_Impl {
        fn ProviderOptions(&self) -> WinResult<ProviderOptions> {
            Ok(ProviderOptions(
                ProviderOptions_ServerSideProvider.0 | ProviderOptions_UseComThreading.0,
            ))
        }

        fn GetPatternProvider(&self, _patternid: UIA_PATTERN_ID) -> WinResult<IUnknown> {
            com_null()
        }

        fn GetPropertyValue(&self, propertyid: UIA_PROPERTY_ID) -> WinResult<VARIANT> {
            match propertyid {
                UIA_ControlTypePropertyId => Ok(variant_i4(UIA_ToolBarControlTypeId.0)),
                UIA_LocalizedControlTypePropertyId => Ok(variant_bstr("toolbar")),
                UIA_NamePropertyId => {
                    let name = self
                        .shared
                        .root_name
                        .lock()
                        .map(|g| g.clone())
                        .unwrap_or_else(|_| DEFAULT_PILL_NAME.to_string());
                    Ok(variant_bstr(&name))
                }
                UIA_AutomationIdPropertyId => Ok(variant_bstr("sushi.pill")),
                UIA_IsControlElementPropertyId | UIA_IsContentElementPropertyId => {
                    Ok(variant_bool(true))
                }
                UIA_IsKeyboardFocusablePropertyId | UIA_HasKeyboardFocusPropertyId => {
                    Ok(variant_bool(false))
                }
                UIA_IsEnabledPropertyId => Ok(variant_bool(self.shared.is_live_window())),
                UIA_IsOffscreenPropertyId => {
                    Ok(variant_bool(!self.shared.visible.load(Ordering::Acquire)))
                }
                _ => Ok(VARIANT::default()),
            }
        }

        fn HostRawElementProvider(&self) -> WinResult<IRawElementProviderSimple> {
            if !self.shared.is_live_window() {
                return com_null();
            }
            // SAFETY: Root fragment wraps a real live Win32 HWND.
            unsafe { UiaHostProviderFromHwnd(self.shared.hwnd()) }
        }
    }

    impl IRawElementProviderFragment_Impl for PillRootProvider_Impl {
        fn Navigate(&self, direction: NavigateDirection) -> WinResult<IRawElementProviderFragment> {
            let mut inner = self
                .shared
                .inner
                .lock()
                .map_err(|_| Error::from_hresult(HRESULT(0x8000_4005_u32 as i32)))?;
            let target_id = match direction {
                NavigateDirection_FirstChild => inner.chips.first().map(|c| c.chip_id.clone()),
                NavigateDirection_LastChild => inner.chips.last().map(|c| c.chip_id.clone()),
                _ => None,
            };
            match target_id {
                Some(id) => Ok(self.shared.get_or_create_chip_provider(&mut inner, &id)),
                None => com_null(),
            }
        }

        fn GetRuntimeId(&self) -> WinResult<*mut SAFEARRAY> {
            // Standard contract for HWND-hosted fragment root: return NULL SAFEARRAY.
            Ok(core::ptr::null_mut())
        }

        fn BoundingRectangle(&self) -> WinResult<UiaRect> {
            if !self.shared.is_live_window() {
                return Err(Error::from_hresult(HRESULT(UIA_E_ELEMENTNOTAVAILABLE)));
            }
            let mut rc = RECT::default();
            // SAFETY: Validated live HWND.
            unsafe {
                GetWindowRect(self.shared.hwnd(), &mut rc)?;
            }
            Ok(UiaRect {
                left: rc.left as f64,
                top: rc.top as f64,
                width: (rc.right - rc.left).max(0) as f64,
                height: (rc.bottom - rc.top).max(0) as f64,
            })
        }

        fn GetEmbeddedFragmentRoots(&self) -> WinResult<*mut SAFEARRAY> {
            Ok(core::ptr::null_mut())
        }

        fn SetFocus(&self) -> WinResult<()> {
            if !self.shared.is_live_window() {
                return Err(Error::from_hresult(HRESULT(UIA_E_ELEMENTNOTAVAILABLE)));
            }
            // SAFETY: Posting custom focus request to UI thread avoids cross-thread focus deadlocks.
            unsafe {
                PostMessageW(Some(self.shared.hwnd()), WM_APP_PILL_FOCUS_CHIP, WPARAM(1), LPARAM(0))?;
            }
            Ok(())
        }

        fn FragmentRoot(&self) -> WinResult<IRawElementProviderFragmentRoot> {
            match self.shared.root_fragment() {
                Some(r) => Ok(r),
                None => com_null(),
            }
        }
    }

    impl IRawElementProviderFragmentRoot_Impl for PillRootProvider_Impl {
        fn ElementProviderFromPoint(
            &self,
            x: f64,
            y: f64,
        ) -> WinResult<IRawElementProviderFragment> {
            if !self.shared.is_live_window() {
                return Err(Error::from_hresult(HRESULT(UIA_E_ELEMENTNOTAVAILABLE)));
            }
            let mut pt = POINT {
                x: x.round() as i32,
                y: y.round() as i32,
            };
            // SAFETY: Validated live HWND; converts screen coordinates to live DPI client pixels.
            let ok = unsafe { ScreenToClient(self.shared.hwnd(), &mut pt).as_bool() };
            if !ok {
                return com_null();
            }
            let mut inner = self
                .shared
                .inner
                .lock()
                .map_err(|_| Error::from_hresult(HRESULT(0x8000_4005_u32 as i32)))?;
            if let Some(idx) = find_chip_at_point(&inner.chips, pt.x, pt.y) {
                let chip_id = inner.chips[idx].chip_id.clone();
                return Ok(self.shared.get_or_create_chip_provider(&mut inner, &chip_id));
            }
            let mut rc = RECT::default();
            // SAFETY: Validated live HWND.
            let in_client = unsafe {
                GetClientRect(self.shared.hwnd(), &mut rc).is_ok()
                    && pt.x >= rc.left
                    && pt.x <= rc.right
                    && pt.y >= rc.top
                    && pt.y <= rc.bottom
            };
            if in_client
                && let Some(root) = inner.root_provider.as_ref().map(|r| r.0.clone())
                && let Ok(frag) = root.cast::<IRawElementProviderFragment>()
            {
                return Ok(frag);
            }
            com_null()
        }

        fn GetFocus(&self) -> WinResult<IRawElementProviderFragment> {
            let mut inner = self
                .shared
                .inner
                .lock()
                .map_err(|_| Error::from_hresult(HRESULT(0x8000_4005_u32 as i32)))?;
            let fid = inner
                .focused_chip_id
                .clone()
                .or_else(|| {
                    inner
                        .chips
                        .iter()
                        .find(|c| c.has_keyboard_focus)
                        .map(|c| c.chip_id.clone())
                });
            match fid {
                Some(id) if inner.chips.iter().any(|c| c.chip_id == id) => {
                    Ok(self.shared.get_or_create_chip_provider(&mut inner, &id))
                }
                _ => com_null(),
            }
        }
    }

    #[implement(
        IRawElementProviderSimple,
        IRawElementProviderFragment,
        IInvokeProvider,
        IToggleProvider
    )]
    struct PillChipProvider {
        shared: Arc<PillUiaShared>,
        chip_id: String,
    }

    impl PillChipProvider {
        fn snapshot(&self) -> Option<(usize, PillChipSpec, bool)> {
            let inner = self.shared.inner.lock().ok()?;
            let idx = inner.chips.iter().position(|c| c.chip_id == self.chip_id)?;
            let chip = inner.chips[idx].clone();
            let focused = chip.has_keyboard_focus
                || inner.focused_chip_id.as_deref() == Some(self.chip_id.as_str());
            Some((idx, chip, focused))
        }

        fn self_unknown(&self) -> WinResult<IUnknown> {
            match self.shared.chip_fragment(&self.chip_id) {
                Some(frag) => frag.cast::<IUnknown>(),
                None => com_null(),
            }
        }

        fn post_command(&self, require_toggle: bool) -> WinResult<()> {
            if !self.shared.is_live_window() {
                return Err(Error::from_hresult(HRESULT(UIA_E_ELEMENTNOTAVAILABLE)));
            }
            let Some((_idx, chip, _focused)) = self.snapshot() else {
                return Err(Error::from_hresult(HRESULT(UIA_E_ELEMENTNOTAVAILABLE)));
            };
            if !chip.is_enabled {
                return Err(Error::from_hresult(HRESULT(UIA_E_ELEMENTNOTENABLED)));
            }
            if require_toggle && !chip.is_toggle {
                return Err(Error::from_hresult(HRESULT(0x8000_4002_u32 as i32))); // E_NOINTERFACE
            }
            // SAFETY: Dispatches through the exact same WM_COMMAND handler as physical clicks,
            // avoiding GIL acquisition inside COM calls.
            unsafe {
                PostMessageW(
                    Some(self.shared.hwnd()),
                    WM_COMMAND_MSG,
                    WPARAM(chip.command_id as usize),
                    LPARAM(0),
                )?;
            }
            Ok(())
        }
    }

    impl IRawElementProviderSimple_Impl for PillChipProvider_Impl {
        fn ProviderOptions(&self) -> WinResult<ProviderOptions> {
            Ok(ProviderOptions(
                ProviderOptions_ServerSideProvider.0 | ProviderOptions_UseComThreading.0,
            ))
        }

        fn GetPatternProvider(&self, patternid: UIA_PATTERN_ID) -> WinResult<IUnknown> {
            let Some((_idx, chip, _focused)) = self.snapshot() else {
                return com_null();
            };
            match patternid {
                UIA_InvokePatternId => self.self_unknown(),
                UIA_TogglePatternId if chip.is_toggle => self.self_unknown(),
                _ => com_null(),
            }
        }

        fn GetPropertyValue(&self, propertyid: UIA_PROPERTY_ID) -> WinResult<VARIANT> {
            let Some((_idx, chip, focused)) = self.snapshot() else {
                return Ok(VARIANT::default());
            };
            match propertyid {
                UIA_ControlTypePropertyId => Ok(variant_i4(UIA_ButtonControlTypeId.0)),
                UIA_LocalizedControlTypePropertyId => Ok(variant_bstr(if chip.is_toggle {
                    "toggle button"
                } else {
                    "button"
                })),
                UIA_NamePropertyId => Ok(variant_bstr(&chip.name)),
                UIA_AutomationIdPropertyId => Ok(variant_bstr(&chip.automation_id)),
                UIA_HelpTextPropertyId => Ok(variant_bstr(&chip.help_text)),
                UIA_IsControlElementPropertyId | UIA_IsContentElementPropertyId => {
                    Ok(variant_bool(true))
                }
                UIA_IsKeyboardFocusablePropertyId => Ok(variant_bool(chip.is_enabled)),
                UIA_HasKeyboardFocusPropertyId => Ok(variant_bool(focused)),
                UIA_IsEnabledPropertyId => Ok(variant_bool(chip.is_enabled)),
                UIA_IsOffscreenPropertyId => {
                    Ok(variant_bool(!self.shared.visible.load(Ordering::Acquire)))
                }
                UIA_IsInvokePatternAvailablePropertyId => Ok(variant_bool(true)),
                UIA_IsTogglePatternAvailablePropertyId => Ok(variant_bool(chip.is_toggle)),
                UIA_ToggleToggleStatePropertyId if chip.is_toggle => Ok(variant_i4(
                    if chip.toggle_state {
                        ToggleState_On.0
                    } else {
                        ToggleState_Off.0
                    },
                )),
                _ => Ok(VARIANT::default()),
            }
        }

        fn HostRawElementProvider(&self) -> WinResult<IRawElementProviderSimple> {
            com_null()
        }
    }

    impl IRawElementProviderFragment_Impl for PillChipProvider_Impl {
        fn Navigate(&self, direction: NavigateDirection) -> WinResult<IRawElementProviderFragment> {
            let mut inner = self
                .shared
                .inner
                .lock()
                .map_err(|_| Error::from_hresult(HRESULT(0x8000_4005_u32 as i32)))?;
            let Some(idx) = inner.chips.iter().position(|c| c.chip_id == self.chip_id) else {
                return com_null();
            };
            match direction {
                NavigateDirection_Parent => match inner.root_provider.as_ref().map(|r| r.0.clone()) {
                    Some(root) => root.cast::<IRawElementProviderFragment>(),
                    None => com_null(),
                },
                NavigateDirection_NextSibling => {
                    if let Some(next_id) = inner.chips.get(idx + 1).map(|c| c.chip_id.clone()) {
                        Ok(self.shared.get_or_create_chip_provider(&mut inner, &next_id))
                    } else {
                        com_null()
                    }
                }
                NavigateDirection_PreviousSibling => {
                    if idx > 0 {
                        let prev_id = inner.chips[idx - 1].chip_id.clone();
                        Ok(self.shared.get_or_create_chip_provider(&mut inner, &prev_id))
                    } else {
                        com_null()
                    }
                }
                _ => com_null(),
            }
        }

        fn GetRuntimeId(&self) -> WinResult<*mut SAFEARRAY> {
            make_child_runtime_id(self.shared.hwnd, &self.chip_id)
        }

        fn BoundingRectangle(&self) -> WinResult<UiaRect> {
            if !self.shared.is_live_window() {
                return Err(Error::from_hresult(HRESULT(UIA_E_ELEMENTNOTAVAILABLE)));
            }
            let Some((_idx, chip, _focused)) = self.snapshot() else {
                return Err(Error::from_hresult(HRESULT(UIA_E_ELEMENTNOTAVAILABLE)));
            };
            let (x1, y1, x2, y2) = chip.rect_client;
            let mut tl = POINT { x: x1, y: y1 };
            let mut br = POINT { x: x2, y: y2 };
            // SAFETY: Validated live HWND; aligns chip client pixels with live DPI screen space.
            unsafe {
                if !ClientToScreen(self.shared.hwnd(), &mut tl).as_bool()
                    || !ClientToScreen(self.shared.hwnd(), &mut br).as_bool()
                {
                    return Err(Error::from_hresult(HRESULT(UIA_E_ELEMENTNOTAVAILABLE)));
                }
            }
            Ok(UiaRect {
                left: tl.x as f64,
                top: tl.y as f64,
                width: (br.x - tl.x).max(0) as f64,
                height: (br.y - tl.y).max(0) as f64,
            })
        }

        fn GetEmbeddedFragmentRoots(&self) -> WinResult<*mut SAFEARRAY> {
            Ok(core::ptr::null_mut())
        }

        fn SetFocus(&self) -> WinResult<()> {
            if !self.shared.is_live_window() {
                return Err(Error::from_hresult(HRESULT(UIA_E_ELEMENTNOTAVAILABLE)));
            }
            let Some((idx, chip, _focused)) = self.snapshot() else {
                return Err(Error::from_hresult(HRESULT(UIA_E_ELEMENTNOTAVAILABLE)));
            };
            if !chip.is_enabled {
                return Err(Error::from_hresult(HRESULT(UIA_E_ELEMENTNOTENABLED)));
            }
            // SAFETY: Posts focus activation request cleanly to UI thread.
            unsafe {
                PostMessageW(
                    Some(self.shared.hwnd()),
                    WM_APP_PILL_FOCUS_CHIP,
                    WPARAM(1),
                    LPARAM(idx as isize),
                )?;
            }
            Ok(())
        }

        fn FragmentRoot(&self) -> WinResult<IRawElementProviderFragmentRoot> {
            match self.shared.root_fragment() {
                Some(r) => Ok(r),
                None => com_null(),
            }
        }
    }

    impl IInvokeProvider_Impl for PillChipProvider_Impl {
        fn Invoke(&self) -> WinResult<()> {
            self.post_command(false)?;
            // SAFETY: Skip event allocation entirely when no UIA client is listening.
            unsafe {
                if UiaClientsAreListening().as_bool()
                    && let Some(frag) = self.shared.chip_fragment(&self.chip_id)
                    && let Ok(simple) = frag.cast::<IRawElementProviderSimple>()
                {
                    let _ = UiaRaiseAutomationEvent(&simple, UIA_Invoke_InvokedEventId);
                }
            }
            Ok(())
        }
    }

    impl IToggleProvider_Impl for PillChipProvider_Impl {
        fn Toggle(&self) -> WinResult<()> {
            self.post_command(true)
        }

        fn ToggleState(&self) -> WinResult<ToggleState> {
            let Some((_idx, chip, _focused)) = self.snapshot() else {
                return Err(Error::from_hresult(HRESULT(UIA_E_ELEMENTNOTAVAILABLE)));
            };
            if !chip.is_toggle {
                return Err(Error::from_hresult(HRESULT(0x8000_4002_u32 as i32)));
            }
            Ok(if chip.toggle_state {
                ToggleState_On
            } else {
                ToggleState_Off
            })
        }
    }

    static PILL_HOSTS: LazyLock<Mutex<HashMap<isize, Arc<PillUiaShared>>>> =
        LazyLock::new(|| Mutex::new(HashMap::new()));

    fn get_host(hwnd: isize) -> Option<Arc<PillUiaShared>> {
        PILL_HOSTS.lock().ok()?.get(&hwnd).cloned()
    }

    pub fn register_pill(hwnd: isize, root_name: Option<String>) -> bool {
        if hwnd == 0 {
            return false;
        }
        // SAFETY: Reject fake/mock HWNDs cleanly so unit tests with synthetic integers are safe no-ops.
        if !unsafe { IsWindow(Some(HWND(hwnd as *mut c_void))).as_bool() } {
            return false;
        }
        let name = root_name
            .filter(|s| !s.trim().is_empty())
            .unwrap_or_else(|| DEFAULT_PILL_NAME.to_string());
        let Ok(mut map) = PILL_HOSTS.lock() else {
            return false;
        };
        if let Some(existing) = map.get(&hwnd) {
            if let Ok(mut rn) = existing.root_name.lock() {
                *rn = name;
            }
            existing.alive.store(true, Ordering::Release);
            return true;
        }
        let shared = Arc::new(PillUiaShared {
            hwnd,
            alive: AtomicBool::new(true),
            visible: AtomicBool::new(true),
            root_name: Mutex::new(name),
            inner: Mutex::new(PillUiaInner {
                chips: Vec::new(),
                focused_chip_id: None,
                root_provider: None,
                chip_providers: HashMap::new(),
            }),
        });
        let root: IRawElementProviderFragmentRoot = PillRootProvider {
            shared: Arc::clone(&shared),
        }
        .into();
        if let Ok(mut inner) = shared.inner.lock() {
            inner.root_provider = Some(SendOwnProvider(root));
        }
        map.insert(hwnd, shared);
        true
    }

    pub fn sync_chips(hwnd: isize, chips: Vec<PillChipSpec>, visible: bool) -> bool {
        let Some(shared) = get_host(hwnd) else {
            return false;
        };
        let was_visible = shared.visible.swap(visible, Ordering::AcqRel);
        let (diff, root_opt, removed_frags, changed_frags) = {
            let Ok(mut inner) = shared.inner.lock() else {
                return false;
            };
            let diff = compute_chip_diff(&inner.chips, &chips);
            inner.chips = chips;
            inner.focused_chip_id = inner
                .chips
                .iter()
                .find(|c| c.has_keyboard_focus)
                .map(|c| c.chip_id.clone())
                .or_else(|| {
                    inner
                        .focused_chip_id
                        .clone()
                        .filter(|fid| inner.chips.iter().any(|c| &c.chip_id == fid))
                });
            let mut removed_frags = Vec::with_capacity(diff.removed_ids.len());
            for rid in &diff.removed_ids {
                if let Some(frag) = inner.chip_providers.remove(rid) {
                    removed_frags.push(frag.0);
                }
            }
            let mut changed_frags: HashMap<String, IRawElementProviderFragment> = HashMap::new();
            for id in diff
                .changed_name
                .iter()
                .map(|x| &x.0)
                .chain(diff.changed_help.iter().map(|x| &x.0))
                .chain(diff.changed_enabled.iter().map(|x| &x.0))
                .chain(diff.changed_toggle.iter().map(|x| &x.0))
                .chain(diff.changed_focus.iter().map(|x| &x.0))
            {
                if let Some(frag) = inner.chip_providers.get(id) {
                    changed_frags.insert(id.clone(), frag.0.clone());
                }
            }
            (
                diff,
                inner.root_provider.as_ref().map(|r| r.0.clone()),
                removed_frags,
                changed_frags,
            )
        };

        // Disconnect removed chip COM fragments outside lock to avoid re-entrancy deadlocks.
        for frag in removed_frags {
            if let Ok(simple) = frag.cast::<IRawElementProviderSimple>() {
                // SAFETY: Releases UIA Core references to removed child fragment.
                unsafe {
                    let _ = UiaDisconnectProvider(&simple);
                }
            }
        }

        // SAFETY: Guard all event allocations behind UiaClientsAreListening().
        unsafe {
            if !UiaClientsAreListening().as_bool() {
                return true;
            }
            if let Some(root) = root_opt
                && let Ok(root_simple) = root.cast::<IRawElementProviderSimple>()
            {
                if was_visible != visible {
                    let old_v = OwnedVariant::bool_val(!was_visible);
                    let new_v = OwnedVariant::bool_val(!visible);
                    let _ = UiaRaiseAutomationPropertyChangedEvent(
                        &root_simple,
                        UIA_IsOffscreenPropertyId,
                        &old_v.0,
                        &new_v.0,
                    );
                }
                if diff.structure_changed {
                    let _ = UiaRaiseStructureChangedEvent(
                        &root_simple,
                        StructureChangeType_ChildrenInvalidated,
                        core::ptr::null_mut(),
                        0,
                    );
                }
            }
            for (id, old_s, new_s) in &diff.changed_name {
                if let Some(frag) = changed_frags.get(id)
                    && let Ok(simple) = frag.cast::<IRawElementProviderSimple>()
                {
                    let ov = OwnedVariant::bstr_val(old_s);
                    let nv = OwnedVariant::bstr_val(new_s);
                    let _ = UiaRaiseAutomationPropertyChangedEvent(
                        &simple,
                        UIA_NamePropertyId,
                        &ov.0,
                        &nv.0,
                    );
                }
            }
            for (id, old_s, new_s) in &diff.changed_help {
                if let Some(frag) = changed_frags.get(id)
                    && let Ok(simple) = frag.cast::<IRawElementProviderSimple>()
                {
                    let ov = OwnedVariant::bstr_val(old_s);
                    let nv = OwnedVariant::bstr_val(new_s);
                    let _ = UiaRaiseAutomationPropertyChangedEvent(
                        &simple,
                        UIA_HelpTextPropertyId,
                        &ov.0,
                        &nv.0,
                    );
                }
            }
            for (id, old_b, new_b) in &diff.changed_enabled {
                if let Some(frag) = changed_frags.get(id)
                    && let Ok(simple) = frag.cast::<IRawElementProviderSimple>()
                {
                    let ov = OwnedVariant::bool_val(*old_b);
                    let nv = OwnedVariant::bool_val(*new_b);
                    let _ = UiaRaiseAutomationPropertyChangedEvent(
                        &simple,
                        UIA_IsEnabledPropertyId,
                        &ov.0,
                        &nv.0,
                    );
                }
            }
            for (id, old_t, new_t) in &diff.changed_toggle {
                if let Some(frag) = changed_frags.get(id)
                    && let Ok(simple) = frag.cast::<IRawElementProviderSimple>()
                {
                    let ov = OwnedVariant::i4_val(if *old_t {
                        ToggleState_On.0
                    } else {
                        ToggleState_Off.0
                    });
                    let nv = OwnedVariant::i4_val(if *new_t {
                        ToggleState_On.0
                    } else {
                        ToggleState_Off.0
                    });
                    let _ = UiaRaiseAutomationPropertyChangedEvent(
                        &simple,
                        UIA_ToggleToggleStatePropertyId,
                        &ov.0,
                        &nv.0,
                    );
                }
            }
            for (id, old_f, new_f) in &diff.changed_focus {
                if let Some(frag) = changed_frags.get(id)
                    && let Ok(simple) = frag.cast::<IRawElementProviderSimple>()
                {
                    let ov = OwnedVariant::bool_val(*old_f);
                    let nv = OwnedVariant::bool_val(*new_f);
                    let _ = UiaRaiseAutomationPropertyChangedEvent(
                        &simple,
                        UIA_HasKeyboardFocusPropertyId,
                        &ov.0,
                        &nv.0,
                    );
                    if *new_f {
                        let _ =
                            UiaRaiseAutomationEvent(&simple, UIA_AutomationFocusChangedEventId);
                    }
                }
            }
        }
        true
    }

    pub fn set_focused_chip(hwnd: isize, chip_id: Option<String>) -> bool {
        let Some(shared) = get_host(hwnd) else {
            return false;
        };
        let (old_id, valid_new, new_frag, old_frag) = {
            let Ok(mut inner) = shared.inner.lock() else {
                return false;
            };
            let prev = inner.focused_chip_id.clone();
            let valid_new = chip_id.filter(|id| inner.chips.iter().any(|c| &c.chip_id == id));
            for c in &mut inner.chips {
                c.has_keyboard_focus = valid_new.as_deref() == Some(c.chip_id.as_str());
            }
            inner.focused_chip_id = valid_new.clone();
            let old_frag = prev
                .as_deref()
                .and_then(|id| inner.chip_providers.get(id).map(|f| f.0.clone()));
            let new_frag = valid_new
                .as_deref()
                .map(|id| shared.get_or_create_chip_provider(&mut inner, id));
            (prev, valid_new, new_frag, old_frag)
        };
        if old_id == valid_new {
            return true;
        }
        // SAFETY: Only raise UIA focus events when clients are actively listening.
        unsafe {
            if !UiaClientsAreListening().as_bool() {
                return true;
            }
            if let Some(frag) = old_frag
                && let Ok(simple) = frag.cast::<IRawElementProviderSimple>()
            {
                let ov = OwnedVariant::bool_val(true);
                let nv = OwnedVariant::bool_val(false);
                let _ = UiaRaiseAutomationPropertyChangedEvent(
                    &simple,
                    UIA_HasKeyboardFocusPropertyId,
                    &ov.0,
                    &nv.0,
                );
            }
            if let Some(frag) = new_frag
                && let Ok(simple) = frag.cast::<IRawElementProviderSimple>()
            {
                let ov = OwnedVariant::bool_val(false);
                let nv = OwnedVariant::bool_val(true);
                let _ = UiaRaiseAutomationPropertyChangedEvent(
                    &simple,
                    UIA_HasKeyboardFocusPropertyId,
                    &ov.0,
                    &nv.0,
                );
                let _ = UiaRaiseAutomationEvent(&simple, UIA_AutomationFocusChangedEventId);
            }
        }
        true
    }

    pub fn handle_wm_getobject(hwnd: isize, wparam: usize, lparam: isize) -> Option<isize> {
        if !is_uia_root_object_lparam(lparam) {
            return None;
        }
        let shared = get_host(hwnd)?;
        if !shared.is_live_window() {
            return None;
        }
        let root = shared.root_fragment()?;
        let simple = root.cast::<IRawElementProviderSimple>().ok()?;
        // SAFETY: Returns server-side UIA provider for this HWND when lParam == UiaRootObjectId.
        let lres = unsafe {
            UiaReturnRawElementProvider(shared.hwnd(), WPARAM(wparam), LPARAM(lparam), &simple)
        };
        Some(lres.0)
    }

    pub fn unregister_pill(hwnd: isize) -> bool {
        let removed = {
            let Ok(mut map) = PILL_HOSTS.lock() else {
                return false;
            };
            map.remove(&hwnd)
        };
        let Some(shared) = removed else {
            return false;
        };
        shared.alive.store(false, Ordering::Release);
        let (root_opt, chip_frags) = {
            let Ok(mut inner) = shared.inner.lock() else {
                return true;
            };
            let root = inner.root_provider.take().map(|r| r.0);
            let frags: Vec<IRawElementProviderFragment> =
                inner.chip_providers.drain().map(|(_, v)| v.0).collect();
            inner.chips.clear();
            inner.focused_chip_id = None;
            (root, frags)
        };
        // Disconnect all cached COM fragments & root outside lock to break cycles and free handles.
        for frag in chip_frags {
            if let Ok(simple) = frag.cast::<IRawElementProviderSimple>() {
                // SAFETY: Releases UIA Core references held for this child fragment.
                unsafe {
                    let _ = UiaDisconnectProvider(&simple);
                }
            }
        }
        if let Some(root) = root_opt
            && let Ok(simple) = root.cast::<IRawElementProviderSimple>()
        {
            // SAFETY: Releases UIA Core references held for the root fragment.
            unsafe {
                let _ = UiaDisconnectProvider(&simple);
            }
        }
        true
    }

    pub fn active_provider_count() -> usize {
        PILL_HOSTS.lock().map(|m| m.len()).unwrap_or(0)
    }

    pub fn get_window_display_affinity(hwnd: isize) -> u32 {
        if hwnd == 0 {
            return 0;
        }
        let mut affinity: u32 = 0;
        // SAFETY: Queries Win32 display affinity (0x11 = WDA_EXCLUDEFROMCAPTURE).
        unsafe {
            if GetWindowDisplayAffinity(HWND(hwnd as *mut c_void), &mut affinity).is_ok() {
                affinity
            } else {
                0
            }
        }
    }
}

#[cfg(not(windows))]
mod win_provider {
    use super::*;

    pub fn register_pill(_hwnd: isize, _root_name: Option<String>) -> bool {
        false
    }
    pub fn sync_chips(_hwnd: isize, _chips: Vec<PillChipSpec>, _visible: bool) -> bool {
        false
    }
    pub fn set_focused_chip(_hwnd: isize, _chip_id: Option<String>) -> bool {
        false
    }
    pub fn handle_wm_getobject(_hwnd: isize, _wparam: usize, _lparam: isize) -> Option<isize> {
        None
    }
    pub fn unregister_pill(_hwnd: isize) -> bool {
        false
    }
    pub fn active_provider_count() -> usize {
        0
    }
    pub fn get_window_display_affinity(_hwnd: isize) -> u32 {
        0
    }
}

pub use win_provider::{
    active_provider_count, get_window_display_affinity, handle_wm_getobject, register_pill,
    set_focused_chip, sync_chips, unregister_pill,
};

#[pyfunction]
#[pyo3(name = "register_pill", signature = (hwnd, root_name = None))]
fn register_pill_py(hwnd: isize, root_name: Option<String>) -> bool {
    register_pill(hwnd, root_name)
}

#[pyfunction]
#[pyo3(name = "sync_chips", signature = (hwnd, chips, visible = true))]
fn sync_chips_py(hwnd: isize, chips: Vec<PillChipSpec>, visible: bool) -> bool {
    sync_chips(hwnd, chips, visible)
}

#[pyfunction]
#[pyo3(name = "handle_wm_getobject", signature = (hwnd, wparam, lparam))]
fn handle_wm_getobject_py(hwnd: isize, wparam: usize, lparam: isize) -> Option<isize> {
    handle_wm_getobject(hwnd, wparam, lparam)
}

#[pyfunction]
#[pyo3(name = "set_focused_chip", signature = (hwnd, chip_id = None))]
fn set_focused_chip_py(hwnd: isize, chip_id: Option<String>) -> bool {
    set_focused_chip(hwnd, chip_id)
}

#[pyfunction]
#[pyo3(name = "unregister_pill", signature = (hwnd))]
fn unregister_pill_py(hwnd: isize) -> bool {
    unregister_pill(hwnd)
}

#[pyfunction]
#[pyo3(name = "active_provider_count")]
fn active_provider_count_py() -> usize {
    active_provider_count()
}

#[pyfunction]
#[pyo3(name = "get_window_display_affinity", signature = (hwnd))]
fn get_window_display_affinity_py(hwnd: isize) -> u32 {
    get_window_display_affinity(hwnd)
}

pub fn register_submodule(parent: &Bound<'_, PyModule>) -> PyResult<()> {
    let sub = PyModule::new(parent.py(), "pill_uia")?;
    sub.add_class::<PillChipSpec>()?;
    sub.add_function(wrap_pyfunction!(register_pill_py, &sub)?)?;
    sub.add_function(wrap_pyfunction!(sync_chips_py, &sub)?)?;
    sub.add_function(wrap_pyfunction!(handle_wm_getobject_py, &sub)?)?;
    sub.add_function(wrap_pyfunction!(set_focused_chip_py, &sub)?)?;
    sub.add_function(wrap_pyfunction!(unregister_pill_py, &sub)?)?;
    sub.add_function(wrap_pyfunction!(active_provider_count_py, &sub)?)?;
    sub.add_function(wrap_pyfunction!(get_window_display_affinity_py, &sub)?)?;
    parent.add_submodule(&sub)?;
    Ok(())
}
