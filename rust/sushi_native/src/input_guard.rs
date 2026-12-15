//! Native Win32 WH_KEYBOARD_LL + WH_MOUSE_LL physical input guard (`0.0%` idle CPU).

use std::sync::atomic::{AtomicBool, AtomicI64, AtomicU8, AtomicU32, AtomicU64, Ordering};
use std::sync::{Arc, Mutex};
use std::thread::JoinHandle;

use pyo3::prelude::*;

const REASON_NONE: u8 = 0;
const REASON_ESCAPE: u8 = 1;
const REASON_KEYBOARD: u8 = 2;
const REASON_MOUSE: u8 = 3;

#[derive(Default)]
struct GuardState {
    monitoring_active: AtomicBool,
    hooks_active: AtomicBool,
    triggered: AtomicBool,
    stop_requested: AtomicBool,
    reason_code: AtomicU8,
    delta_bits: AtomicU64,
    expected_x: AtomicI64,
    expected_y: AtomicI64,
    deadzone_bits: AtomicU64,
    hook_thread_id: AtomicU32,
    filtered_injected_count: AtomicU64,
    physical_event_count: AtomicU64,
    double_esc_only: AtomicBool,
    double_esc_window_ms: AtomicU64,
    last_esc_down_ms: AtomicU64,
    esc_is_down: AtomicBool,
}

impl GuardState {
    fn new(deadzone_px: f64, double_esc_only: bool, double_esc_window_ms: u64) -> Self {
        Self {
            deadzone_bits: AtomicU64::new(deadzone_px.max(1.0).to_bits()),
            double_esc_only: AtomicBool::new(double_esc_only),
            double_esc_window_ms: AtomicU64::new(double_esc_window_ms.max(50)),
            ..Self::default()
        }
    }

    fn record_escape_press(&self, now_ms: u64, is_key_down: bool) -> bool {
        if !is_key_down {
            self.esc_is_down.store(false, Ordering::Release);
            return false;
        }
        if self.esc_is_down.swap(true, Ordering::AcqRel) {
            return false;
        }
        let prev = self.last_esc_down_ms.load(Ordering::Acquire);
        let window = self.double_esc_window_ms.load(Ordering::Acquire);
        if prev > 0 && now_ms.saturating_sub(prev) < window {
            self.last_esc_down_ms.store(0, Ordering::Release);
            return true;
        }
        self.last_esc_down_ms.store(now_ms, Ordering::Release);
        false
    }

    fn reason_str(code: u8) -> Option<&'static str> {
        match code {
            REASON_ESCAPE => Some("escape_key"),
            REASON_KEYBOARD => Some("keyboard_input"),
            REASON_MOUSE => Some("cursor_divergence"),
            _ => None,
        }
    }

    fn try_trip(&self, code: u8, delta: f64, disp: &std::thread::Thread) {
        if self
            .triggered
            .compare_exchange(false, true, Ordering::AcqRel, Ordering::Acquire)
            .is_ok()
        {
            self.reason_code.store(code, Ordering::Release);
            self.delta_bits.store(delta.to_bits(), Ordering::Release);
            self.physical_event_count.fetch_add(1, Ordering::Relaxed);
            disp.unpark();
        }
    }
}

#[cfg(windows)]
mod win32_hooks {
    use super::{GuardState, REASON_ESCAPE, REASON_KEYBOARD, REASON_MOUSE};
    use std::cell::RefCell;
    use std::sync::atomic::Ordering;
    use std::sync::{Arc, mpsc};
    use std::thread::{self, JoinHandle, Thread};

    use windows::Win32::Foundation::{HINSTANCE, LPARAM, LRESULT, WPARAM};
    use windows::Win32::System::LibraryLoader::GetModuleHandleW;
    use windows::Win32::System::SystemInformation::GetTickCount64;
    use windows::Win32::System::Threading::GetCurrentThreadId;
    use windows::Win32::UI::WindowsAndMessaging::{
        CallNextHookEx, GetMessageW, HHOOK, KBDLLHOOKSTRUCT, MSG, MSLLHOOKSTRUCT, PM_NOREMOVE,
        PeekMessageW, PostThreadMessageW, SetWindowsHookExW, UnhookWindowsHookEx, WH_KEYBOARD_LL,
        WH_MOUSE_LL, WM_KEYDOWN, WM_KEYUP, WM_LBUTTONDOWN, WM_MBUTTONDOWN, WM_MOUSEMOVE,
        WM_MOUSEWHEEL, WM_QUIT, WM_RBUTTONDOWN, WM_SYSKEYDOWN, WM_SYSKEYUP, WM_XBUTTONDOWN,
    };

    struct HookThreadCtx {
        state: Arc<GuardState>,
        dispatch_thread: Thread,
        kbd_hook: usize,
        mouse_hook: usize,
    }

    thread_local! {
        static HOOK_CTX: RefCell<Option<HookThreadCtx>> = const { RefCell::new(None) };
    }

    fn next_hook(hhk_raw: usize, ncode: i32, wparam: WPARAM, lparam: LPARAM) -> LRESULT {
        let hhk = (hhk_raw != 0).then_some(HHOOK(hhk_raw as *mut core::ffi::c_void));
        // SAFETY: Forwarding to the next hook in the Win32 chain per MSDN contract.
        unsafe { CallNextHookEx(hhk, ncode, wparam, lparam) }
    }

    // SAFETY: Windows invokes this static HOOKPROC on the hook thread with valid WPARAM/LPARAM.
    unsafe extern "system" fn kbd_hook_proc(ncode: i32, wparam: WPARAM, lparam: LPARAM) -> LRESULT {
        let mut hhk_raw: usize = 0;
        HOOK_CTX.with(|cell| {
            let borrow = cell.borrow();
            let Some(ctx) = borrow.as_ref() else { return };
            hhk_raw = ctx.kbd_hook;
            if ncode >= 0 && lparam.0 != 0 {
                // SAFETY: `lparam` points to `KBDLLHOOKSTRUCT` when `ncode >= 0`.
                let kbd = unsafe { &*(lparam.0 as *const KBDLLHOOKSTRUCT) };
                if (kbd.flags.0 & 0x12) != 0 {
                    ctx.state
                        .filtered_injected_count
                        .fetch_add(1, Ordering::Relaxed);
                } else {
                    let wp = wparam.0 as u32;
                    let is_down = wp == WM_KEYDOWN || wp == WM_SYSKEYDOWN;
                    let is_up = wp == WM_KEYUP || wp == WM_SYSKEYUP;
                    if ctx.state.monitoring_active.load(Ordering::Acquire) {
                        if ctx.state.double_esc_only.load(Ordering::Acquire) {
                            if kbd.vkCode == 0x1B && (is_down || is_up) {
                                // SAFETY: `GetTickCount64` has no preconditions.
                                let now_ms = unsafe { GetTickCount64() };
                                if ctx.state.record_escape_press(now_ms, is_down) {
                                    ctx.state.try_trip(REASON_ESCAPE, 0.0, &ctx.dispatch_thread);
                                }
                            }
                        } else if is_down {
                            let code = if kbd.vkCode == 0x1B {
                                REASON_ESCAPE
                            } else {
                                REASON_KEYBOARD
                            };
                            ctx.state.try_trip(code, 0.0, &ctx.dispatch_thread);
                        }
                    }
                }
            }
        });
        next_hook(hhk_raw, ncode, wparam, lparam)
    }

    // SAFETY: Windows invokes this static HOOKPROC on the hook thread with valid WPARAM/LPARAM.
    unsafe extern "system" fn mouse_hook_proc(
        ncode: i32,
        wparam: WPARAM,
        lparam: LPARAM,
    ) -> LRESULT {
        let mut hhk_raw: usize = 0;
        HOOK_CTX.with(|cell| {
            let borrow = cell.borrow();
            let Some(ctx) = borrow.as_ref() else { return };
            hhk_raw = ctx.mouse_hook;
            if ncode >= 0 && lparam.0 != 0 {
                // SAFETY: `lparam` points to `MSLLHOOKSTRUCT` when `ncode >= 0`.
                let ms = unsafe { &*(lparam.0 as *const MSLLHOOKSTRUCT) };
                let (ix, iy) = (i64::from(ms.pt.x), i64::from(ms.pt.y));
                if (ms.flags & 0x03) != 0 {
                    ctx.state.expected_x.store(ix, Ordering::Relaxed);
                    ctx.state.expected_y.store(iy, Ordering::Relaxed);
                    ctx.state
                        .filtered_injected_count
                        .fetch_add(1, Ordering::Relaxed);
                } else if ctx.state.monitoring_active.load(Ordering::Acquire)
                    && !ctx.state.triggered.load(Ordering::Acquire)
                {
                    let ex = ctx.state.expected_x.load(Ordering::Relaxed);
                    let ey = ctx.state.expected_y.load(Ordering::Relaxed);
                    let dz = f64::from_bits(ctx.state.deadzone_bits.load(Ordering::Relaxed));
                    let delta = ((ix - ex) as f64).hypot((iy - ey) as f64);
                    let wp = wparam.0 as u32;
                    let trip = if wp == WM_MOUSEMOVE {
                        delta > dz
                    } else {
                        matches!(
                            wp,
                            WM_LBUTTONDOWN
                                | WM_RBUTTONDOWN
                                | WM_MBUTTONDOWN
                                | WM_MOUSEWHEEL
                                | WM_XBUTTONDOWN
                        )
                    };
                    if trip {
                        ctx.state
                            .try_trip(REASON_MOUSE, delta, &ctx.dispatch_thread);
                    }
                }
            }
        });
        next_hook(hhk_raw, ncode, wparam, lparam)
    }

    pub fn spawn_hook_thread(
        state: Arc<GuardState>,
        dispatch_thread: Thread,
    ) -> Result<JoinHandle<()>, String> {
        let (ready_tx, ready_rx) = mpsc::sync_channel::<bool>(1);
        let handle = thread::Builder::new()
            .name("sushi-rust-ll-hooks".to_string())
            .spawn(move || {
                // SAFETY: Initialize Win32 thread message queue on this dedicated hook thread.
                let tid = unsafe { GetCurrentThreadId() };
                state.hook_thread_id.store(tid, Ordering::Release);
                let mut init_msg = MSG::default();
                // SAFETY: Stack-allocated MSG struct.
                let _ = unsafe { PeekMessageW(&mut init_msg, None, 0, 0, PM_NOREMOVE) };
                // SAFETY: Current process HMODULE.
                let hmod = unsafe { GetModuleHandleW(None) }
                    .ok()
                    .map(|m| HINSTANCE(m.0));

                HOOK_CTX.with(|cell| {
                    *cell.borrow_mut() = Some(HookThreadCtx {
                        state: Arc::clone(&state),
                        dispatch_thread,
                        kbd_hook: 0,
                        mouse_hook: 0,
                    });
                });

                let kbd_res = {
                    // SAFETY: Valid static HOOKPROC pointer on this dedicated hook thread.
                    unsafe { SetWindowsHookExW(WH_KEYBOARD_LL, Some(kbd_hook_proc), hmod, 0) }
                };
                let mouse_res = {
                    // SAFETY: Valid static HOOKPROC pointer on this dedicated hook thread.
                    unsafe { SetWindowsHookExW(WH_MOUSE_LL, Some(mouse_hook_proc), hmod, 0) }
                };
                let (hhk_kbd, hhk_mouse) = (kbd_res.ok(), mouse_res.ok());
                let ok = hhk_kbd.is_some() && hhk_mouse.is_some();

                HOOK_CTX.with(|cell| {
                    if let Some(ctx) = cell.borrow_mut().as_mut() {
                        ctx.kbd_hook = hhk_kbd.map_or(0, |h| h.0 as usize);
                        ctx.mouse_hook = hhk_mouse.map_or(0, |h| h.0 as usize);
                    }
                });
                state.hooks_active.store(ok, Ordering::Release);
                let _ = ready_tx.send(ok);

                if ok {
                    let mut msg = MSG::default();
                    while !state.stop_requested.load(Ordering::Acquire) {
                        // SAFETY: Blocking GetMessageW consumes 0.0% idle CPU.
                        if unsafe { GetMessageW(&mut msg, None, 0, 0) }.0 <= 0 {
                            break;
                        }
                    }
                }
                for h in [hhk_kbd, hhk_mouse].into_iter().flatten() {
                    // SAFETY: Unhooking handle installed on this thread.
                    let _ = unsafe { UnhookWindowsHookEx(h) };
                }
                HOOK_CTX.with(|cell| *cell.borrow_mut() = None);
                state.hooks_active.store(false, Ordering::Release);
                state.hook_thread_id.store(0, Ordering::Release);
            })
            .map_err(|e| format!("Failed to spawn hook thread: {e}"))?;

        if !ready_rx.recv().unwrap_or(false) {
            let _ = handle.join();
            return Err("SetWindowsHookExW failed".to_string());
        }
        Ok(handle)
    }

    pub fn post_quit(tid: u32) {
        if tid != 0 {
            // SAFETY: Posting WM_QUIT to our own dedicated hook thread ID.
            let _ = unsafe { PostThreadMessageW(tid, WM_QUIT, WPARAM(0), LPARAM(0)) };
        }
    }
}

#[cfg(not(windows))]
mod win32_hooks {
    use super::GuardState;
    use std::sync::Arc;
    use std::thread::{JoinHandle, Thread};

    pub fn spawn_hook_thread(
        _state: Arc<GuardState>,
        _dispatch_thread: Thread,
    ) -> Result<JoinHandle<()>, String> {
        Err("Win32 hooks only supported on Windows".to_string())
    }
    pub fn post_quit(_tid: u32) {}
}

#[pyclass(name = "NativeInputGuard")]
pub struct NativeInputGuard {
    state: Arc<GuardState>,
    hook_thread: Mutex<Option<JoinHandle<()>>>,
    dispatch_thread: Mutex<Option<JoinHandle<()>>>,
}

impl NativeInputGuard {
    fn stop_internal(&self) {
        self.state.monitoring_active.store(false, Ordering::Release);
        self.state.stop_requested.store(true, Ordering::Release);
        win32_hooks::post_quit(self.state.hook_thread_id.load(Ordering::Acquire));
        if let Some(disp) = self.dispatch_thread.lock().ok().and_then(|mut g| g.take()) {
            disp.thread().unpark();
            let _ = disp.join();
        }
        if let Some(hook) = self.hook_thread.lock().ok().and_then(|mut g| g.take()) {
            let _ = hook.join();
        }
        self.state.hooks_active.store(false, Ordering::Release);
    }
}

impl Drop for NativeInputGuard {
    fn drop(&mut self) {
        self.stop_internal();
    }
}

#[pymethods]
impl NativeInputGuard {
    #[new]
    #[pyo3(signature = (deadzone_px = 15.0, double_esc_only = false, double_esc_window_ms = 800))]
    fn new(deadzone_px: f64, double_esc_only: bool, double_esc_window_ms: u64) -> Self {
        Self {
            state: Arc::new(GuardState::new(
                deadzone_px,
                double_esc_only,
                double_esc_window_ms,
            )),
            hook_thread: Mutex::new(None),
            dispatch_thread: Mutex::new(None),
        }
    }

    #[pyo3(signature = (on_takeover, expected_x = 0, expected_y = 0))]
    fn start(
        &self,
        py: Python<'_>,
        on_takeover: Py<PyAny>,
        expected_x: i64,
        expected_y: i64,
    ) -> PyResult<bool> {
        py.detach(|| self.stop_internal());
        self.state.expected_x.store(expected_x, Ordering::Relaxed);
        self.state.expected_y.store(expected_y, Ordering::Relaxed);
        self.state.triggered.store(false, Ordering::Release);
        self.state.reason_code.store(REASON_NONE, Ordering::Release);
        self.state
            .delta_bits
            .store(0.0_f64.to_bits(), Ordering::Release);
        self.state.stop_requested.store(false, Ordering::Release);
        self.state.monitoring_active.store(true, Ordering::Release);

        let disp_state = Arc::clone(&self.state);
        let disp_handle = std::thread::Builder::new()
            .name("sushi-rust-ll-dispatch".to_string())
            .spawn(move || {
                let mut notified = false;
                while !disp_state.stop_requested.load(Ordering::Acquire) {
                    if !notified && disp_state.triggered.load(Ordering::Acquire) {
                        let code = disp_state.reason_code.load(Ordering::Acquire);
                        if let Some(reason) = GuardState::reason_str(code) {
                            let delta =
                                f64::from_bits(disp_state.delta_bits.load(Ordering::Acquire));
                            notified = true;
                            Python::attach(|py| {
                                let _ = on_takeover.call1(py, (reason, delta));
                            });
                        }
                    }
                    if disp_state.stop_requested.load(Ordering::Acquire) {
                        break;
                    }
                    std::thread::park();
                }
                Python::attach(|_| drop(on_takeover));
            })
            .map_err(|e| pyo3::exceptions::PyRuntimeError::new_err(e.to_string()))?;

        let disp_thread = disp_handle.thread().clone();
        if let Ok(mut guard) = self.dispatch_thread.lock() {
            *guard = Some(disp_handle);
        }
        match win32_hooks::spawn_hook_thread(Arc::clone(&self.state), disp_thread) {
            Ok(hook_handle) => {
                if let Ok(mut guard) = self.hook_thread.lock() {
                    *guard = Some(hook_handle);
                }
                Ok(true)
            }
            Err(_) => {
                py.detach(|| self.stop_internal());
                Ok(false)
            }
        }
    }

    fn stop(&self, py: Python<'_>) {
        py.detach(|| self.stop_internal());
    }

    fn set_expected_cursor(&self, x: i64, y: i64) {
        self.state.expected_x.store(x, Ordering::Relaxed);
        self.state.expected_y.store(y, Ordering::Relaxed);
    }

    fn reset_trigger(&self) {
        self.state.triggered.store(false, Ordering::Release);
        self.state.reason_code.store(REASON_NONE, Ordering::Release);
        self.state
            .delta_bits
            .store(0.0_f64.to_bits(), Ordering::Release);
    }

    #[getter]
    fn is_active(&self) -> bool {
        self.state.monitoring_active.load(Ordering::Acquire)
    }
    #[getter]
    fn hooks_active(&self) -> bool {
        self.state.hooks_active.load(Ordering::Acquire)
    }
    #[getter]
    fn hook_thread_id(&self) -> u32 {
        self.state.hook_thread_id.load(Ordering::Acquire)
    }
    #[getter]
    fn filtered_injected_count(&self) -> u64 {
        self.state.filtered_injected_count.load(Ordering::Relaxed)
    }
    #[getter]
    fn physical_event_count(&self) -> u64 {
        self.state.physical_event_count.load(Ordering::Relaxed)
    }
    #[getter]
    fn triggered_delta_px(&self) -> f64 {
        f64::from_bits(self.state.delta_bits.load(Ordering::Acquire))
    }
    #[getter]
    fn triggered_reason(&self) -> Option<&'static str> {
        self.state
            .triggered
            .load(Ordering::Acquire)
            .then(|| GuardState::reason_str(self.state.reason_code.load(Ordering::Acquire)))
            .flatten()
    }
}

pub fn register_submodule(parent: &Bound<'_, PyModule>) -> PyResult<()> {
    let sub = PyModule::new(parent.py(), "input_guard")?;
    sub.add_class::<NativeInputGuard>()?;
    for name in [
        "is_injected_keyboard_flags",
        "is_injected_mouse_flags",
        "classify_ll_keyboard_event",
        "classify_ll_mouse_event",
    ] {
        sub.setattr(name, parent.getattr(name)?)?;
    }
    parent.add_submodule(&sub)?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn guard_state_initial_values() {
        let g = NativeInputGuard::new(15.0, false, 800);
        assert!(!g.is_active());
        assert!(!g.hooks_active());
        assert_eq!(g.filtered_injected_count(), 0);
        assert_eq!(g.triggered_reason(), None);
    }

    #[test]
    fn double_esc_window_detection() {
        let s = GuardState::new(15.0, true, 800);
        assert!(!s.record_escape_press(1000, true));
        assert!(!s.record_escape_press(1020, true)); // auto-repeat ignored
        assert!(!s.record_escape_press(1050, false)); // keyup
        assert!(!s.record_escape_press(2000, true)); // > 800ms: no trigger
        assert!(!s.record_escape_press(2040, false));
        assert!(s.record_escape_press(2350, true)); // < 800ms: triggers!
    }
}
