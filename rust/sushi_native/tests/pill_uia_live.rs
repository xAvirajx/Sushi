use sushi_native::pill_uia::{
    PillChipSpec, WDA_EXCLUDEFROMCAPTURE_FLAG, active_provider_count, chip_runtime_suffix,
    compute_chip_diff, find_chip_at_point, is_uia_root_object_lparam,
};

fn sample_chips() -> Vec<PillChipSpec> {
    vec![
        PillChipSpec::new(
            "focus".into(),
            "sushi.pill.focus".into(),
            "Focus".into(),
            "Focus Guard: Off".into(),
            1007,
            (130, 5, 180, 31),
            true,
            true,
            false,
            false,
        ),
        PillChipSpec::new(
            "undo".into(),
            "sushi.pill.undo".into(),
            "Undo".into(),
            "Undo last action".into(),
            1006,
            (185, 5, 233, 31),
            true,
            false,
            false,
            false,
        ),
        PillChipSpec::new(
            "mode".into(),
            "sushi.pill.mode".into(),
            "Mode".into(),
            "Mode: Background".into(),
            1004,
            (238, 5, 328, 31),
            true,
            false,
            false,
            false,
        ),
        PillChipSpec::new(
            "private".into(),
            "sushi.pill.private".into(),
            "Private".into(),
            "Private Mode: Off".into(),
            1005,
            (333, 5, 393, 31),
            true,
            true,
            false,
            false,
        ),
        PillChipSpec::new(
            "stop".into(),
            "sushi.pill.stop".into(),
            "Stop".into(),
            "Emergency Stop".into(),
            1001,
            (398, 5, 448, 31),
            true,
            false,
            false,
            false,
        ),
    ]
}

#[test]
fn uia_lparam_accepts_sign_and_zero_extended_root_id() {
    assert!(is_uia_root_object_lparam(-25));
    assert!(is_uia_root_object_lparam(0x0000_0000_FFFF_FFE7_u64 as isize));
    assert!(!is_uia_root_object_lparam(-4)); // OBJID_CLIENT
    assert!(!is_uia_root_object_lparam(0));
}

#[test]
fn chip_diff_and_hit_testing_detect_changes_without_storms() {
    let chips = sample_chips();
    assert_eq!(find_chip_at_point(&chips, 150, 18), Some(0));
    assert_eq!(find_chip_at_point(&chips, 420, 18), Some(4));
    assert_eq!(find_chip_at_point(&chips, 10, 18), None);
    assert_ne!(chip_runtime_suffix("mode"), chip_runtime_suffix("private"));
    assert!(chip_runtime_suffix("stop") > 0);
    assert_eq!(chip_runtime_suffix("custom_chip"), chip_runtime_suffix("custom_chip"));

    let no_diff = compute_chip_diff(&chips, &chips);
    assert!(!no_diff.structure_changed);
    assert!(no_diff.removed_ids.is_empty());
    assert!(no_diff.changed_toggle.is_empty());
    assert!(no_diff.changed_help.is_empty());

    let mut updated = chips.clone();
    updated[3].toggle_state = true;
    updated[3].help_text = "Private Mode: On".into();
    updated[0].has_keyboard_focus = true;
    let prop_diff = compute_chip_diff(&chips, &updated);
    assert!(!prop_diff.structure_changed);
    assert_eq!(
        prop_diff.changed_toggle,
        vec![("private".into(), false, true)]
    );
    assert_eq!(
        prop_diff.changed_help,
        vec![("private".into(), "Private Mode: Off".into(), "Private Mode: On".into())]
    );
    assert_eq!(
        prop_diff.changed_focus,
        vec![("focus".into(), false, true)]
    );

    let shortened = updated[..4].to_vec();
    let struct_diff = compute_chip_diff(&updated, &shortened);
    assert!(struct_diff.structure_changed);
    assert_eq!(struct_diff.removed_ids, vec!["stop".to_string()]);
}

#[cfg(windows)]
#[test]
fn live_win32_pill_uia_tree_invoke_toggle_wda_and_zero_leaks() {
    use core::ffi::c_void;
    use std::sync::{
        Arc,
        atomic::{AtomicBool, AtomicU32, AtomicUsize, Ordering},
        mpsc,
    };
    use std::thread;
    use std::time::Duration;

    use sushi_native::pill_uia::{
        WM_APP_PILL_FOCUS_CHIP, WM_COMMAND_MSG, WM_GETOBJECT_MSG, get_window_display_affinity,
        handle_wm_getobject, register_pill, set_focused_chip, sync_chips, unregister_pill,
    };
    use windows::Win32::Foundation::{HWND, LPARAM, LRESULT, WPARAM};
    use windows::Win32::System::Com::{
        CLSCTX_INPROC_SERVER, COINIT_MULTITHREADED, CoCreateInstance, CoInitializeEx,
        CoUninitialize,
    };
    use windows::Win32::System::LibraryLoader::GetModuleHandleW;
    use windows::Win32::UI::Accessibility::*;
    use windows::Win32::UI::WindowsAndMessaging::{
        CreateWindowExW, DefWindowProcW, DispatchMessageW, GetMessageW,
        GetWindowRect, LWA_ALPHA, MSG, PostMessageW, PostQuitMessage, RegisterClassExW,
        SW_HIDE, SW_SHOWNOACTIVATE, SetLayeredWindowAttributes, SetWindowDisplayAffinity,
        ShowWindow, TranslateMessage, UnregisterClassW, WINDOW_DISPLAY_AFFINITY, WNDCLASSEXW,
        WS_EX_LAYERED, WS_EX_NOACTIVATE, WS_EX_TOOLWINDOW, WS_EX_TOPMOST, WS_POPUP, WS_VISIBLE,
    };
    use windows::core::w;

    struct TestState {
        last_cmd: AtomicU32,
        cmd_count: AtomicUsize,
        focus_req: AtomicBool,
    }

    static ACTIVE_STATE: std::sync::OnceLock<std::sync::Mutex<Option<Arc<TestState>>>> =
        std::sync::OnceLock::new();

    unsafe extern "system" fn test_wndproc(
        hwnd: HWND,
        msg: u32,
        wparam: WPARAM,
        lparam: LPARAM,
    ) -> LRESULT {
        if msg == WM_GETOBJECT_MSG
            && let Some(res) = handle_wm_getobject(hwnd.0 as isize, wparam.0, lparam.0)
        {
            return LRESULT(res);
        }
        if msg == WM_COMMAND_MSG
            && let Some(st) = ACTIVE_STATE.get().and_then(|m| m.lock().ok()?.clone())
        {
            st.last_cmd.store((wparam.0 & 0xFFFF) as u32, Ordering::SeqCst);
            st.cmd_count.fetch_add(1, Ordering::SeqCst);
            return LRESULT(0);
        }
        if msg == WM_APP_PILL_FOCUS_CHIP
            && let Some(st) = ACTIVE_STATE.get().and_then(|m| m.lock().ok()?.clone())
        {
            st.focus_req.store(true, Ordering::SeqCst);
            return LRESULT(0);
        }
        if msg == 0x0002 {
            // WM_DESTROY
            unregister_pill(hwnd.0 as isize);
            unsafe { PostQuitMessage(0) };
            return LRESULT(0);
        }
        unsafe { DefWindowProcW(hwnd, msg, wparam, lparam) }
    }

    let state = Arc::new(TestState {
        last_cmd: AtomicU32::new(0),
        cmd_count: AtomicUsize::new(0),
        focus_req: AtomicBool::new(false),
    });
    *ACTIVE_STATE
        .get_or_init(|| std::sync::Mutex::new(None))
        .lock()
        .unwrap() = Some(state.clone());

    let baseline_hosts = active_provider_count();
    let (tx, rx) = mpsc::channel::<isize>();

    let ui_thread = thread::spawn(move || unsafe {
        let hinst = GetModuleHandleW(None).unwrap();
        let cls = w!("SushiPillUiaTestWindow");
        let wc = WNDCLASSEXW {
            cbSize: core::mem::size_of::<WNDCLASSEXW>() as u32,
            lpfnWndProc: Some(test_wndproc),
            hInstance: hinst.into(),
            lpszClassName: cls,
            ..Default::default()
        };
        let _ = RegisterClassExW(&wc);
        let hwnd = CreateWindowExW(
            WS_EX_TOPMOST | WS_EX_LAYERED | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE,
            cls,
            w!("Sushi Pill"),
            WS_POPUP | WS_VISIBLE,
            100,
            100,
            480,
            36,
            None,
            None,
            Some(hinst.into()),
            None,
        )
        .unwrap();
        let _ = SetLayeredWindowAttributes(hwnd, windows::Win32::Foundation::COLORREF(0), 255, LWA_ALPHA);
        let _ = ShowWindow(hwnd, SW_SHOWNOACTIVATE);
        SetWindowDisplayAffinity(hwnd, WINDOW_DISPLAY_AFFINITY(WDA_EXCLUDEFROMCAPTURE_FLAG))
            .expect("SetWindowDisplayAffinity(WDA_EXCLUDEFROMCAPTURE) failed");
        assert!(register_pill(hwnd.0 as isize, Some("Sushi Pill".into())));
        assert!(sync_chips(hwnd.0 as isize, sample_chips(), true));
        tx.send(hwnd.0 as isize).unwrap();

        let mut msg = MSG::default();
        while GetMessageW(&mut msg, None, 0, 0).0 > 0 {
            let _ = TranslateMessage(&msg);
            DispatchMessageW(&msg);
        }
        let _ = UnregisterClassW(cls, Some(hinst.into()));
    });

    let hwnd_val = rx.recv_timeout(Duration::from_secs(5)).unwrap();
    let hwnd = HWND(hwnd_val as *mut c_void);

    // Check WDA_EXCLUDEFROMCAPTURE (0x11)
    assert_eq!(get_window_display_affinity(hwnd_val), WDA_EXCLUDEFROMCAPTURE_FLAG);

    // Hide/show cycles + repeated UIA tree queries from an MTA thread
    unsafe {
        let _ = CoInitializeEx(None, COINIT_MULTITHREADED);
        {
            let uia: IUIAutomation =
                CoCreateInstance(&CUIAutomation8, None, CLSCTX_INPROC_SERVER)
                    .or_else(|_| CoCreateInstance(&CUIAutomation, None, CLSCTX_INPROC_SERVER))
                    .unwrap();
            let root = uia.ElementFromHandle(hwnd).unwrap();
            assert_eq!(String::from_utf16_lossy(&root.CurrentName().unwrap()), "Sushi Pill");
            assert_eq!(root.CurrentControlType().unwrap(), UIA_ToolBarControlTypeId);
            assert!(!root.CurrentIsKeyboardFocusable().unwrap().as_bool());

            let walker = uia.ControlViewWalker().unwrap();
            let mut win_rc = windows::Win32::Foundation::RECT::default();
            GetWindowRect(hwnd, &mut win_rc).unwrap();

            let mut names = Vec::new();
            let mut child_opt = walker.GetFirstChildElement(&root).ok();
            while let Some(child) = child_opt {
                assert_eq!(child.CurrentControlType().unwrap(), UIA_ButtonControlTypeId);
                assert!(child.CurrentIsKeyboardFocusable().unwrap().as_bool());
                let br = child.CurrentBoundingRectangle().unwrap();
                assert!(br.right > br.left && br.bottom > br.top);
                assert!(br.left >= win_rc.left && br.right <= win_rc.right);
                assert!(br.top >= win_rc.top && br.bottom <= win_rc.bottom);

                let name = String::from_utf16_lossy(&child.CurrentName().unwrap());
                let aid = String::from_utf16_lossy(&child.CurrentAutomationId().unwrap());
                assert!(aid.starts_with("sushi.pill."));

                // Non-toggle button must NOT expose TogglePattern
                if name == "Stop" {
                    assert!(child.GetCurrentPattern(UIA_TogglePatternId).is_err());
                    let inv: IUIAutomationInvokePattern =
                        child.GetCurrentPatternAs(UIA_InvokePatternId).unwrap();
                    inv.Invoke().unwrap();
                }
                if name == "Private" {
                    let tog: IUIAutomationTogglePattern =
                        child.GetCurrentPatternAs(UIA_TogglePatternId).unwrap();
                    assert_eq!(tog.CurrentToggleState().unwrap(), ToggleState_Off);
                    tog.Toggle().unwrap();
                }
                names.push(name);
                child_opt = walker.GetNextSiblingElement(&child).ok();
            }
            assert!(names.len() >= 5);
            assert_eq!(names, vec!["Focus", "Undo", "Mode", "Private", "Stop"]);

            // ElementFromPoint resolves directly to chip under cursor (Mode center: 100 + 283, 100 + 18)
            let pt = windows::Win32::Foundation::POINT { x: win_rc.left + 283, y: win_rc.top + 18 };
            let hit = uia.ElementFromPoint(pt).unwrap();
            assert_eq!(String::from_utf16_lossy(&hit.CurrentAutomationId().unwrap()), "sushi.pill.mode");

            // Focus tracking via set_focused_chip
            assert!(set_focused_chip(hwnd_val, Some("undo".into())));
            let focused = walker
                .GetFirstChildElement(&root)
                .and_then(|c| walker.GetNextSiblingElement(&c))
                .unwrap();
            assert!(focused.CurrentHasKeyboardFocus().unwrap().as_bool());

            // Repeated hide/show & query cycles
            for _ in 0..10 {
                let _ = ShowWindow(hwnd, SW_HIDE);
                let _ = sync_chips(hwnd_val, sample_chips(), false);
                let _ = ShowWindow(hwnd, SW_SHOWNOACTIVATE);
                let _ = sync_chips(hwnd_val, sample_chips(), true);
                let el = uia.ElementFromHandle(hwnd).unwrap();
                let _ = walker.GetFirstChildElement(&el).unwrap();
            }
            assert_eq!(get_window_display_affinity(hwnd_val), WDA_EXCLUDEFROMCAPTURE_FLAG);
        }
        CoUninitialize();
    }

    // Give posted WM_COMMAND messages a moment to drain
    let deadline = std::time::Instant::now() + Duration::from_secs(2);
    while state.cmd_count.load(Ordering::SeqCst) < 2 && std::time::Instant::now() < deadline {
        thread::sleep(Duration::from_millis(10));
    }
    assert!(state.cmd_count.load(Ordering::SeqCst) >= 2);

    unsafe {
        let _ = PostMessageW(Some(hwnd), 0x0010 /* WM_CLOSE */, WPARAM(0), LPARAM(0));
    }
    ui_thread.join().unwrap();
    assert_eq!(active_provider_count(), baseline_hosts);
}
