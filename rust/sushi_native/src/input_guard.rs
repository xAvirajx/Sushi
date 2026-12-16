//! Hardened Win32 WH_KEYBOARD_LL + WH_MOUSE_LL physical input guard (`0.0%` idle CPU).
//!
//! Features:
//! - Dedicated high-priority Win32 hook message-loop thread (`THREAD_PRIORITY_HIGHEST`).
//! - Custom `dwExtraInfo` magic signature filtering (`SUSHI_SYNTHETIC_EXTRA_INFO`) so only
//!   Sushi-injected events are ignored when strict filtering is enabled.
//! - 6.0px Euclidean mouse takeover threshold (configurable assistive-pointer tolerance).
//! - Any physical key press during active execution OR Double-Esc (<= 500ms) in ANY mode.
//! - Atomic `ABORT_FLAG`, immediate queue flush, and explicit key-up release for all 11 modifiers.

use std::collections::VecDeque;
use std::sync::atomic::{AtomicBool, AtomicI64, AtomicU8, AtomicU32, AtomicU64, Ordering};
use std::sync::{Arc, LazyLock, Mutex, Weak};
use std::thread::JoinHandle;

use pyo3::prelude::*;

pub const SUSHI_SYNTHETIC_EXTRA_INFO: usize = 0x5355_5348;
pub const DEFAULT_TAKEOVER_DEADZONE_PX: f64 = 6.0;
pub const DEFAULT_DOUBLE_ESC_WINDOW_MS: u64 = 500;

/// All 11 Windows modifier virtual-key codes released on takeover/abort.
pub const MODIFIER_VKS: [u16; 11] = [
    0x11, // VK_CONTROL
    0xA2, // VK_LCONTROL
    0xA3, // VK_RCONTROL
    0x12, // VK_MENU (Alt)
    0xA4, // VK_LMENU
    0xA5, // VK_RMENU
    0x10, // VK_SHIFT
    0xA0, // VK_LSHIFT
    0xA1, // VK_RSHIFT
    0x5B, // VK_LWIN
    0x5C, // VK_RWIN
];

const REASON_NONE: u8 = 0;
const REASON_ESCAPE: u8 = 1;
const REASON_KEYBOARD: u8 = 2;
const REASON_MOUSE: u8 = 3;
const REASON_MANUAL_ABORT: u8 = 4;

const VK_ESCAPE: u32 = 0x1B;
const LLKHF_EXTENDED_OR_INJECTED_MASK: u32 = 0x12; // LLKHF_INJECTED (0x10) | LLKHF_LOWER_IL_INJECTED (0x02)
const LLMHF_INJECTED_MASK: u32 = 0x03; // LLMHF_INJECTED (0x01) | LLMHF_LOWER_IL_INJECTED (0x02)

const WM_KEYDOWN_U32: u32 = 0x0100;
const WM_KEYUP_U32: u32 = 0x0101;
const WM_SYSKEYDOWN_U32: u32 = 0x0104;
const WM_SYSKEYUP_U32: u32 = 0x0105;
const WM_MOUSEMOVE_U32: u32 = 0x0200;
const WM_LBUTTONDOWN_U32: u32 = 0x0201;
const WM_RBUTTONDOWN_U32: u32 = 0x0204;
const WM_MBUTTONDOWN_U32: u32 = 0x0207;
const WM_MOUSEWHEEL_U32: u32 = 0x020A;
const WM_XBUTTONDOWN_U32: u32 = 0x020B;

/// Global atomic abort flag flipped immediately on any physical takeover or Double-Esc abort.
pub static ABORT_FLAG: AtomicBool = AtomicBool::new(false);

static ACTIVE_GUARDS: LazyLock<Mutex<Vec<Weak<GuardState>>>> = LazyLock::new(|| Mutex::new(Vec::new()));

fn register_guard_state(state: &Arc<GuardState>) {
    if let Ok(mut list) = ACTIVE_GUARDS.lock() {
        list.retain(|w| w.strong_count() > 0);
        list.push(Arc::downgrade(state));
    }
}

/// Atomically flip global `ABORT_FLAG` and flush all registered `NativeInputGuard` action queues.
pub fn trigger_global_abort_rust() -> u64 {
    ABORT_FLAG.store(true, Ordering::Release);
    let mut flushed_total = 0u64;
    if let Ok(mut list) = ACTIVE_GUARDS.lock() {
        list.retain(|w| {
            if let Some(st) = w.upgrade() {
                let prev = st.flushed_count.load(Ordering::Acquire);
                st.try_trip(REASON_MANUAL_ABORT, 0.0, None);
                let after = st.flushed_count.load(Ordering::Acquire);
                flushed_total += after.saturating_sub(prev);
                true
            } else {
                false
            }
        });
    }
    flushed_total
}

#[derive(Clone, Debug)]
struct QueuedAction {
    label: String,
    x: i64,
    y: i64,
}

#[derive(Default)]
struct GuardState {
    monitoring_active: AtomicBool,
    hooks_active: AtomicBool,
    triggered: AtomicBool,
    abort_flag: AtomicBool,
    stop_requested: AtomicBool,
    test_mode: AtomicBool,
    reason_code: AtomicU8,
    delta_bits: AtomicU64,
    expected_x: AtomicI64,
    expected_y: AtomicI64,
    deadzone_bits: AtomicU64,
    hook_thread_id: AtomicU32,
    filtered_injected_count: AtomicU64,
    physical_event_count: AtomicU64,
    flushed_count: AtomicU64,
    double_esc_only: AtomicBool,
    double_esc_window_ms: AtomicU64,
    require_extra_info: AtomicBool,
    last_esc_down_ms: AtomicU64,
    esc_is_down: AtomicBool,
    queued_actions: Mutex<VecDeque<QueuedAction>>,
    held_modifiers: Mutex<Vec<u16>>,
    recorded_releases: Mutex<Vec<u16>>,
}

impl GuardState {
    fn new(
        deadzone_px: f64,
        double_esc_only: bool,
        double_esc_window_ms: u64,
        require_extra_info: bool,
    ) -> Self {
        Self {
            deadzone_bits: AtomicU64::new(deadzone_px.max(1.0).to_bits()),
            double_esc_only: AtomicBool::new(double_esc_only),
            double_esc_window_ms: AtomicU64::new(double_esc_window_ms.max(50)),
            require_extra_info: AtomicBool::new(require_extra_info),
            ..Self::default()
        }
    }

    fn is_sushi_injected(&self, flags: u32, injected_mask: u32, dw_extra_info: usize) -> bool {
        if (flags & injected_mask) == 0 {
            return false;
        }
        if !self.require_extra_info.load(Ordering::Acquire) {
            return true;
        }
        dw_extra_info == SUSHI_SYNTHETIC_EXTRA_INFO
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
        if prev > 0 && now_ms.saturating_sub(prev) <= window {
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
            REASON_MANUAL_ABORT => Some("manual_abort"),
            _ => None,
        }
    }

    fn flush_queue_internal(&self) -> u64 {
        if let Ok(mut q) = self.queued_actions.lock() {
            let n = q.len() as u64;
            if n > 0 {
                q.clear();
                self.flushed_count.fetch_add(n, Ordering::Relaxed);
            }
            n
        } else {
            0
        }
    }

    fn release_modifiers_internal(&self) -> usize {
        if let Ok(mut held) = self.held_modifiers.lock() {
            held.clear();
        }
        if !self.test_mode.load(Ordering::Acquire) {
            win32_hooks::send_modifier_keyups(&MODIFIER_VKS);
        }
        if let Ok(mut rec) = self.recorded_releases.lock() {
            rec.extend_from_slice(&MODIFIER_VKS);
        }
        MODIFIER_VKS.len()
    }

    fn try_trip(&self, code: u8, delta: f64, disp: Option<&std::thread::Thread>) -> bool {
        self.abort_flag.store(true, Ordering::Release);
        ABORT_FLAG.store(true, Ordering::Release);
        self.flush_queue_internal();
        if self
            .triggered
            .compare_exchange(false, true, Ordering::AcqRel, Ordering::Acquire)
            .is_ok()
        {
            self.reason_code.store(code, Ordering::Release);
            self.delta_bits.store(delta.to_bits(), Ordering::Release);
            self.physical_event_count.fetch_add(1, Ordering::Relaxed);
            if self.test_mode.load(Ordering::Acquire) {
                self.release_modifiers_internal();
            }
            if let Some(t) = disp {
                t.unpark();
            }
            true
        } else {
            false
        }
    }

    fn evaluate_keyboard_event(
        &self,
        vk_code: u32,
        flags: u32,
        wparam: u32,
        dw_extra_info: usize,
        now_ms: u64,
        disp: Option<&std::thread::Thread>,
    ) -> bool {
        if self.is_sushi_injected(flags, LLKHF_EXTENDED_OR_INJECTED_MASK, dw_extra_info) {
            self.filtered_injected_count.fetch_add(1, Ordering::Relaxed);
            return false;
        }
        let is_down = wparam == WM_KEYDOWN_U32 || wparam == WM_SYSKEYDOWN_U32;
        let is_up = wparam == WM_KEYUP_U32 || wparam == WM_SYSKEYUP_U32;

        let hooks_armed = self.hooks_active.load(Ordering::Acquire);
        let mon_active = self.monitoring_active.load(Ordering::Acquire);

        // Double-Esc triggers at ANY time in ANY mode while hooks are armed.
        if (hooks_armed || mon_active) && vk_code == VK_ESCAPE && (is_down || is_up) {
            let dbl = self.record_escape_press(now_ms, is_down);
            if dbl {
                return self.try_trip(REASON_ESCAPE, 0.0, disp);
            }
        }

        // During active DRIVE execution, any non-injected physical key press immediately aborts.
        if mon_active && !self.double_esc_only.load(Ordering::Acquire) && is_down {
            let code = if vk_code == VK_ESCAPE {
                REASON_ESCAPE
            } else {
                REASON_KEYBOARD
            };
            return self.try_trip(code, 0.0, disp);
        }
        false
    }

    fn evaluate_mouse_event(
        &self,
        x: i64,
        y: i64,
        flags: u32,
        wparam: u32,
        dw_extra_info: usize,
        disp: Option<&std::thread::Thread>,
    ) -> bool {
        if self.is_sushi_injected(flags, LLMHF_INJECTED_MASK, dw_extra_info) {
            self.expected_x.store(x, Ordering::Relaxed);
            self.expected_y.store(y, Ordering::Relaxed);
            self.filtered_injected_count.fetch_add(1, Ordering::Relaxed);
            return false;
        }
        if !self.monitoring_active.load(Ordering::Acquire)
            || self.double_esc_only.load(Ordering::Acquire)
            || self.triggered.load(Ordering::Acquire)
        {
            return false;
        }
        let ex = self.expected_x.load(Ordering::Relaxed);
        let ey = self.expected_y.load(Ordering::Relaxed);
        let dz = f64::from_bits(self.deadzone_bits.load(Ordering::Relaxed));
        let delta = ((x - ex) as f64).hypot((y - ey) as f64);
        let trip = if wparam == WM_MOUSEMOVE_U32 {
            delta > dz
        } else {
            matches!(
                wparam,
                WM_LBUTTONDOWN_U32
                    | WM_RBUTTONDOWN_U32
                    | WM_MBUTTONDOWN_U32
                    | WM_MOUSEWHEEL_U32
                    | WM_XBUTTONDOWN_U32
            )
        };
        if trip {
            self.try_trip(REASON_MOUSE, delta, disp)
        } else {
            false
        }
    }
}

#[cfg(windows)]
mod win32_hooks {
    use super::{GuardState, SUSHI_SYNTHETIC_EXTRA_INFO};
    use std::cell::RefCell;
    use std::sync::atomic::Ordering;
    use std::sync::{Arc, mpsc};
    use std::thread::{self, JoinHandle, Thread};

    use windows::Win32::Foundation::{HINSTANCE, LPARAM, LRESULT, WPARAM};
    use windows::Win32::System::LibraryLoader::GetModuleHandleW;
    use windows::Win32::System::SystemInformation::GetTickCount64;
    use windows::Win32::System::Threading::{
        GetCurrentThread, GetCurrentThreadId, SetThreadPriority, THREAD_PRIORITY_HIGHEST,
    };
    use windows::Win32::UI::Input::KeyboardAndMouse::{
        INPUT, INPUT_0, INPUT_KEYBOARD, KEYBDINPUT, KEYEVENTF_EXTENDEDKEY, KEYEVENTF_KEYUP,
        SendInput, VIRTUAL_KEY,
    };
    use windows::Win32::UI::WindowsAndMessaging::{
        CallNextHookEx, GetMessageW, HHOOK, KBDLLHOOKSTRUCT, MSG, MSLLHOOKSTRUCT, PM_NOREMOVE,
        PeekMessageW, PostThreadMessageW, SetWindowsHookExW, UnhookWindowsHookEx, WH_KEYBOARD_LL,
        WH_MOUSE_LL, WM_QUIT,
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

    fn is_extended_vk(vk: u16) -> bool {
        matches!(vk, 0xA3 | 0xA5 | 0x5B | 0x5C)
    }

    pub fn send_modifier_keyups(vks: &[u16]) {
        let mut inputs = Vec::with_capacity(vks.len());
        for &vk in vks {
            let mut flags = KEYEVENTF_KEYUP;
            if is_extended_vk(vk) {
                flags |= KEYEVENTF_EXTENDEDKEY;
            }
            inputs.push(INPUT {
                r#type: INPUT_KEYBOARD,
                Anonymous: INPUT_0 {
                    ki: KEYBDINPUT {
                        wVk: VIRTUAL_KEY(vk),
                        wScan: 0,
                        dwFlags: flags,
                        time: 0,
                        dwExtraInfo: SUSHI_SYNTHETIC_EXTRA_INFO,
                    },
                },
            });
        }
        if !inputs.is_empty() {
            // SAFETY: Valid contiguous slice of Win64 40-byte INPUT structs.
            unsafe {
                let _ = SendInput(&inputs, std::mem::size_of::<INPUT>() as i32);
            }
        }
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
                // SAFETY: `GetTickCount64` has no preconditions.
                let now_ms = unsafe { GetTickCount64() };
                ctx.state.evaluate_keyboard_event(
                    kbd.vkCode,
                    kbd.flags.0,
                    wparam.0 as u32,
                    kbd.dwExtraInfo,
                    now_ms,
                    Some(&ctx.dispatch_thread),
                );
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
                ctx.state.evaluate_mouse_event(
                    i64::from(ms.pt.x),
                    i64::from(ms.pt.y),
                    ms.flags,
                    wparam.0 as u32,
                    ms.dwExtraInfo,
                    Some(&ctx.dispatch_thread),
                );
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
                // SAFETY: Elevate hook message-loop thread priority for sub-ms Double-Esc & takeover.
                unsafe {
                    let _ = SetThreadPriority(GetCurrentThread(), THREAD_PRIORITY_HIGHEST);
                }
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

    pub fn send_modifier_keyups(_vks: &[u16]) {}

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
        self.state.test_mode.store(false, Ordering::Release);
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

    fn hooks_alive_internal(&self) -> bool {
        if !self.state.hooks_active.load(Ordering::Acquire) {
            return false;
        }
        if self.state.hook_thread_id.load(Ordering::Acquire) == 0 {
            return false;
        }
        match self.hook_thread.lock() {
            Ok(guard) => guard.as_ref().is_some_and(|h| !h.is_finished()),
            Err(_) => false,
        }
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
    #[pyo3(
        signature = (
            deadzone_px = DEFAULT_TAKEOVER_DEADZONE_PX,
            double_esc_only = false,
            double_esc_window_ms = DEFAULT_DOUBLE_ESC_WINDOW_MS,
            require_extra_info = true
        )
    )]
    fn new(
        deadzone_px: f64,
        double_esc_only: bool,
        double_esc_window_ms: u64,
        require_extra_info: bool,
    ) -> Self {
        let state = Arc::new(GuardState::new(
            deadzone_px,
            double_esc_only,
            double_esc_window_ms,
            require_extra_info,
        ));
        register_guard_state(&state);
        Self {
            state,
            hook_thread: Mutex::new(None),
            dispatch_thread: Mutex::new(None),
        }
    }

    #[pyo3(signature = (on_takeover, expected_x = 0, expected_y = 0, execution_active = true))]
    fn start(
        &self,
        py: Python<'_>,
        on_takeover: Py<PyAny>,
        expected_x: i64,
        expected_y: i64,
        execution_active: bool,
    ) -> PyResult<bool> {
        py.detach(|| self.stop_internal());
        self.state.expected_x.store(expected_x, Ordering::Relaxed);
        self.state.expected_y.store(expected_y, Ordering::Relaxed);
        self.state.triggered.store(false, Ordering::Release);
        self.state.abort_flag.store(false, Ordering::Release);
        ABORT_FLAG.store(false, Ordering::Release);
        self.state.reason_code.store(REASON_NONE, Ordering::Release);
        self.state
            .delta_bits
            .store(0.0_f64.to_bits(), Ordering::Release);
        self.state.last_esc_down_ms.store(0, Ordering::Release);
        self.state.esc_is_down.store(false, Ordering::Release);
        self.state.stop_requested.store(false, Ordering::Release);
        self.state.test_mode.store(false, Ordering::Release);
        self.state
            .monitoring_active
            .store(execution_active, Ordering::Release);

        let disp_state = Arc::clone(&self.state);
        let disp_handle = std::thread::Builder::new()
            .name("sushi-rust-ll-dispatch".to_string())
            .spawn(move || {
                let mut notified = false;
                while !disp_state.stop_requested.load(Ordering::Acquire) {
                    if !notified && disp_state.triggered.load(Ordering::Acquire) {
                        disp_state.release_modifiers_internal();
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

    /// Arm pure-Rust hook/queue state machine without installing OS hooks (deterministic unit tests).
    #[pyo3(signature = (expected_x = 0, expected_y = 0, execution_active = true))]
    fn arm_for_test(&self, expected_x: i64, expected_y: i64, execution_active: bool) {
        self.stop_internal();
        self.state.test_mode.store(true, Ordering::Release);
        self.state.hooks_active.store(true, Ordering::Release);
        self.state
            .monitoring_active
            .store(execution_active, Ordering::Release);
        self.state.triggered.store(false, Ordering::Release);
        self.state.abort_flag.store(false, Ordering::Release);
        ABORT_FLAG.store(false, Ordering::Release);
        self.state.reason_code.store(REASON_NONE, Ordering::Release);
        self.state
            .delta_bits
            .store(0.0_f64.to_bits(), Ordering::Release);
        self.state.expected_x.store(expected_x, Ordering::Relaxed);
        self.state.expected_y.store(expected_y, Ordering::Relaxed);
        self.state.last_esc_down_ms.store(0, Ordering::Release);
        self.state.esc_is_down.store(false, Ordering::Release);
        self.state.flushed_count.store(0, Ordering::Release);
        if let Ok(mut q) = self.state.queued_actions.lock() {
            q.clear();
        }
        if let Ok(mut rec) = self.state.recorded_releases.lock() {
            rec.clear();
        }
        if let Ok(mut held) = self.state.held_modifiers.lock() {
            held.clear();
        }
    }

    fn set_execution_active(&self, active: bool) {
        self.state
            .monitoring_active
            .store(active, Ordering::Release);
    }

    fn set_deadzone_px(&self, deadzone_px: f64) {
        self.state
            .deadzone_bits
            .store(deadzone_px.max(1.0).to_bits(), Ordering::Release);
    }

    fn set_expected_cursor(&self, x: i64, y: i64) {
        self.state.expected_x.store(x, Ordering::Relaxed);
        self.state.expected_y.store(y, Ordering::Relaxed);
    }

    fn reset_trigger(&self) {
        self.state.triggered.store(false, Ordering::Release);
        self.state.abort_flag.store(false, Ordering::Release);
        ABORT_FLAG.store(false, Ordering::Release);
        self.state.reason_code.store(REASON_NONE, Ordering::Release);
        self.state
            .delta_bits
            .store(0.0_f64.to_bits(), Ordering::Release);
    }

    fn trigger_abort(&self) -> u64 {
        let disp = self
            .dispatch_thread
            .lock()
            .ok()
            .and_then(|g| g.as_ref().map(|h| h.thread().clone()));
        self.state
            .try_trip(REASON_MANUAL_ABORT, 0.0, disp.as_ref());
        self.state.flushed_count.load(Ordering::Acquire)
    }

    #[pyo3(signature = (label, x = 0, y = 0))]
    fn enqueue_action(&self, label: &str, x: i64, y: i64) -> bool {
        if self.state.abort_flag.load(Ordering::Acquire)
            || self.state.triggered.load(Ordering::Acquire)
        {
            return false;
        }
        if let Ok(mut q) = self.state.queued_actions.lock() {
            if self.state.abort_flag.load(Ordering::Acquire) {
                return false;
            }
            q.push_back(QueuedAction {
                label: label.to_string(),
                x,
                y,
            });
            true
        } else {
            false
        }
    }

    fn dispatch_next_queued_for_test(&self) -> Option<String> {
        if self.state.abort_flag.load(Ordering::Acquire)
            || self.state.triggered.load(Ordering::Acquire)
        {
            self.state.flush_queue_internal();
            return None;
        }
        let next = self
            .state
            .queued_actions
            .lock()
            .ok()
            .and_then(|mut q| q.pop_front());
        if let Some(item) = next {
            self.state.expected_x.store(item.x, Ordering::Relaxed);
            self.state.expected_y.store(item.y, Ordering::Relaxed);
            Some(item.label)
        } else {
            None
        }
    }

    fn flush_queue(&self) -> u64 {
        self.state.flush_queue_internal()
    }

    fn release_all_modifiers(&self) -> usize {
        self.state.release_modifiers_internal()
    }

    fn mark_modifiers_held_for_test(&self, vks: Vec<u16>) {
        if let Ok(mut held) = self.state.held_modifiers.lock() {
            held.extend(vks);
        }
    }

    fn recorded_modifier_releases(&self) -> Vec<u16> {
        self.state
            .recorded_releases
            .lock()
            .map(|g| g.clone())
            .unwrap_or_default()
    }

    #[pyo3(signature = (x, y, flags = 0, wparam = 0x0200, dw_extra_info = 0))]
    fn simulate_mouse_event(
        &self,
        x: i64,
        y: i64,
        flags: u32,
        wparam: u32,
        dw_extra_info: usize,
    ) -> bool {
        let disp = self
            .dispatch_thread
            .lock()
            .ok()
            .and_then(|g| g.as_ref().map(|h| h.thread().clone()));
        self.state
            .evaluate_mouse_event(x, y, flags, wparam, dw_extra_info, disp.as_ref())
    }

    #[pyo3(signature = (vk_code, flags = 0, wparam = 0x0100, dw_extra_info = 0, now_ms = 0))]
    fn simulate_keyboard_event(
        &self,
        vk_code: u32,
        flags: u32,
        wparam: u32,
        dw_extra_info: usize,
        now_ms: u64,
    ) -> bool {
        let disp = self
            .dispatch_thread
            .lock()
            .ok()
            .and_then(|g| g.as_ref().map(|h| h.thread().clone()));
        self.state.evaluate_keyboard_event(
            vk_code,
            flags,
            wparam,
            dw_extra_info,
            now_ms,
            disp.as_ref(),
        )
    }

    fn hooks_alive(&self) -> bool {
        self.hooks_alive_internal()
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
    fn abort_flag(&self) -> bool {
        self.state.abort_flag.load(Ordering::Acquire)
    }
    #[getter]
    fn deadzone_px(&self) -> f64 {
        f64::from_bits(self.state.deadzone_bits.load(Ordering::Acquire))
    }
    #[getter]
    fn double_esc_window_ms(&self) -> u64 {
        self.state.double_esc_window_ms.load(Ordering::Acquire)
    }
    #[getter]
    fn queued_len(&self) -> usize {
        self.state
            .queued_actions
            .lock()
            .map(|q| q.len())
            .unwrap_or(0)
    }
    #[getter]
    fn flushed_count(&self) -> u64 {
        self.state.flushed_count.load(Ordering::Acquire)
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

#[pyfunction]
#[pyo3(name = "global_abort_flag")]
fn global_abort_flag_py() -> bool {
    ABORT_FLAG.load(Ordering::Acquire)
}

#[pyfunction]
#[pyo3(name = "trigger_global_abort")]
fn trigger_global_abort_py() -> u64 {
    trigger_global_abort_rust()
}

#[pyfunction]
#[pyo3(name = "reset_global_abort_flag")]
fn reset_global_abort_flag_py() {
    ABORT_FLAG.store(false, Ordering::Release);
}

#[pyfunction]
#[pyo3(name = "is_sushi_synthetic_event", signature = (flags, dw_extra_info, is_keyboard = true))]
fn is_sushi_synthetic_event_py(flags: u32, dw_extra_info: usize, is_keyboard: bool) -> bool {
    let mask = if is_keyboard {
        LLKHF_EXTENDED_OR_INJECTED_MASK
    } else {
        LLMHF_INJECTED_MASK
    };
    (flags & mask) != 0 && dw_extra_info == SUSHI_SYNTHETIC_EXTRA_INFO
}

pub fn register_submodule(parent: &Bound<'_, PyModule>) -> PyResult<()> {
    let sub = PyModule::new(parent.py(), "input_guard")?;
    sub.add_class::<NativeInputGuard>()?;
    sub.add("SUSHI_SYNTHETIC_EXTRA_INFO", SUSHI_SYNTHETIC_EXTRA_INFO)?;
    sub.add("DEFAULT_TAKEOVER_DEADZONE_PX", DEFAULT_TAKEOVER_DEADZONE_PX)?;
    sub.add("DEFAULT_DOUBLE_ESC_WINDOW_MS", DEFAULT_DOUBLE_ESC_WINDOW_MS)?;
    sub.add("MODIFIER_VKS", MODIFIER_VKS.to_vec())?;
    sub.add_function(wrap_pyfunction!(global_abort_flag_py, &sub)?)?;
    sub.add_function(wrap_pyfunction!(trigger_global_abort_py, &sub)?)?;
    sub.add_function(wrap_pyfunction!(reset_global_abort_flag_py, &sub)?)?;
    sub.add_function(wrap_pyfunction!(is_sushi_synthetic_event_py, &sub)?)?;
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
        let g = NativeInputGuard::new(
            DEFAULT_TAKEOVER_DEADZONE_PX,
            false,
            DEFAULT_DOUBLE_ESC_WINDOW_MS,
            true,
        );
        assert!(!g.is_active());
        assert!(!g.hooks_active());
        assert!(!g.abort_flag());
        assert_eq!(g.deadzone_px(), 6.0);
        assert_eq!(g.double_esc_window_ms(), 500);
        assert_eq!(g.filtered_injected_count(), 0);
        assert_eq!(g.triggered_reason(), None);
    }

    #[test]
    fn double_esc_window_detection_500ms() {
        let s = GuardState::new(6.0, true, 500, true);
        assert!(!s.record_escape_press(1000, true));
        assert!(!s.record_escape_press(1020, true)); // auto-repeat ignored
        assert!(!s.record_escape_press(1050, false)); // keyup
        assert!(!s.record_escape_press(1600, true)); // > 500ms: no trigger
        assert!(!s.record_escape_press(1640, false));
        assert!(s.record_escape_press(1950, true)); // <= 500ms: triggers!
    }

    #[test]
    fn mouse_6px_abort_flushes_queue_and_releases_modifiers() {
        let g = NativeInputGuard::new(6.0, false, 500, true);
        g.arm_for_test(100, 100, true);
        for i in 0..5 {
            assert!(g.enqueue_action(&format!("act_{i}"), 100, 100));
        }
        // Tagged Sushi synthetic move does NOT abort
        assert!(!g.simulate_mouse_event(
            150,
            150,
            LLMHF_INJECTED_MASK & 0x01,
            WM_MOUSEMOVE_U32,
            SUSHI_SYNTHETIC_EXTRA_INFO,
        ));
        assert_eq!(g.queued_len(), 5);
        // Physical move <= 6px does NOT abort
        assert!(!g.simulate_mouse_event(154, 154, 0, WM_MOUSEMOVE_U32, 0));
        assert_eq!(g.queued_len(), 5);
        // Physical move > 6px aborts, flips abort_flag, flushes 5 actions, releases 11 modifiers
        assert!(g.simulate_mouse_event(157, 150, 0, WM_MOUSEMOVE_U32, 0));
        assert!(g.abort_flag());
        assert_eq!(g.queued_len(), 0);
        assert_eq!(g.flushed_count(), 5);
        assert_eq!(g.recorded_modifier_releases(), MODIFIER_VKS.to_vec());
    }

    #[cfg(all(windows, target_arch = "x86_64"))]
    #[test]
    fn win64_input_struct_size_is_40_bytes() {
        use windows::Win32::UI::Input::KeyboardAndMouse::INPUT;
        assert_eq!(std::mem::size_of::<INPUT>(), 40);
    }
}
