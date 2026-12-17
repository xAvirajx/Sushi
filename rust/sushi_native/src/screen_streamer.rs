//! Smart-diff Win32 GDI BitBlt screen capture + integer downscale + Rust JPEG/PNG/SoM encoder.

use std::sync::{LazyLock, Mutex, MutexGuard};

use jpeg_encoder::{ColorType, Encoder, SamplingFactor};
use pyo3::prelude::*;
use pyo3::types::PyBytes;

use crate::port::{compute_tile_block_hash_u64, downscale_bgra_to_rgb_into};
use crate::som_compositor::{
    SomBox, bgra_to_rgb_region, compute_xxh64, draw_som_overlay, encode_frame_rgb,
    frame_diff_pct_bgra,
};
use crate::uia_tree::{
    DEFAULT_MAX_CONTROLS, DEFAULT_MAX_DEPTH, DEFAULT_UIA_TIMEOUT_MS, UiaControl, controls_from_py,
    format_controls_table_rust, get_private_app_hwnd_rust, normalize_bbox,
    set_private_app_hwnd_rust,
};

const DEFAULT_HIGH_RES_W: usize = 1920;
const DEFAULT_HIGH_RES_H: usize = 1080;

pub const DEFAULT_EXCLUDED_APPS: &[&str] = &[
    "KeePass.exe",
    "KeePassXC.exe",
    "Bitwarden.exe",
    "1Password.exe",
];

// Deep Espresso (#15120F) in BGRA for solid opaque privacy masks
const MASK_MATTE_BGRA: [u8; 4] = [15, 18, 21, 255];
// Subtle Warm Taupe (#887E72) in BGRA for the "MASKED" tag
const MASK_TAG_BGRA: [u8; 4] = [114, 126, 136, 255];

static EXCLUDED_APPS: LazyLock<Mutex<Vec<String>>> = LazyLock::new(|| {
    let mut apps: Vec<String> = DEFAULT_EXCLUDED_APPS
        .iter()
        .map(|s| (*s).to_string())
        .collect();
    if let Ok(raw) = std::env::var("SUSHI_EXCLUDE_APPS") {
        for part in raw.split(',') {
            let clean = part.trim();
            if !clean.is_empty() && !apps.iter().any(|a| a.eq_ignore_ascii_case(clean)) {
                apps.push(clean.to_string());
            }
        }
    }
    Mutex::new(apps)
});

pub fn set_exclude_apps_rust(apps: Vec<String>) {
    let mut cleaned: Vec<String> = Vec::new();
    for item in apps {
        let t = item.trim();
        if !t.is_empty() && !cleaned.iter().any(|a| a.eq_ignore_ascii_case(t)) {
            cleaned.push(t.to_string());
        }
    }
    if let Ok(mut guard) = EXCLUDED_APPS.lock() {
        *guard = cleaned;
    }
}

pub fn get_exclude_apps_rust() -> Vec<String> {
    EXCLUDED_APPS
        .lock()
        .map(|g| g.clone())
        .unwrap_or_else(|_| DEFAULT_EXCLUDED_APPS.iter().map(|s| (*s).to_string()).collect())
}

/// Top-level window metadata in top-to-bottom Z-order for privacy masking.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct PrivacyWindow {
    pub hwnd: isize,
    pub process_name: String,
    pub title: String,
    pub rect: (i32, i32, i32, i32),
    pub is_opaque_occluder: bool,
}

#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct PrivacyMaskOutcome {
    pub privacy_redacted: bool,
    pub masked_apps: Vec<String>,
    pub masked_screen_rects: Vec<(i32, i32, i32, i32)>,
    pub excluded_hwnds: Vec<isize>,
}

/// Fail-closed Z-order occlusion check: only solid, uncloaked, non-transparent, non-tool windows
/// can subtract from an excluded window's mask underneath them.
fn is_window_opaque_occluder(ex_style: u32, layered_opaque: bool) -> bool {
    const WS_EX_TRANSPARENT_BIT: u32 = 0x0000_0020;
    const WS_EX_TOOLWINDOW_BIT: u32 = 0x0000_0080;
    const WS_EX_LAYERED_BIT: u32 = 0x0008_0000;
    const WS_EX_NOREDIR_BIT: u32 = 0x0020_0000;
    const WS_EX_NOACTIVATE_BIT: u32 = 0x0800_0000;
    if (ex_style
        & (WS_EX_TRANSPARENT_BIT | WS_EX_TOOLWINDOW_BIT | WS_EX_NOACTIVATE_BIT | WS_EX_NOREDIR_BIT))
        != 0
    {
        return false;
    }
    if (ex_style & WS_EX_LAYERED_BIT) != 0 && !layered_opaque {
        return false;
    }
    true
}

fn masked_glyph_bits(ch: char) -> Option<[u8; 7]> {
    match ch {
        'M' => Some([0b10001, 0b11011, 0b10101, 0b10001, 0b10001, 0b10001, 0b10001]),
        'A' => Some([0b01110, 0b10001, 0b10001, 0b11111, 0b10001, 0b10001, 0b10001]),
        'S' => Some([0b01111, 0b10000, 0b10000, 0b01110, 0b00001, 0b00001, 0b11110]),
        'K' => Some([0b10001, 0b10010, 0b10100, 0b11000, 0b10100, 0b10010, 0b10001]),
        'E' => Some([0b11111, 0b10000, 0b10000, 0b11110, 0b10000, 0b10000, 0b11111]),
        'D' => Some([0b11110, 0b10001, 0b10001, 0b10001, 0b10001, 0b10001, 0b11110]),
        _ => None,
    }
}

fn clip_rect(r: (i32, i32, i32, i32), bounds: (i32, i32, i32, i32)) -> Option<(i32, i32, i32, i32)> {
    let l = r.0.max(bounds.0);
    let t = r.1.max(bounds.1);
    let ri = r.2.min(bounds.2);
    let b = r.3.min(bounds.3);
    (ri > l && b > t).then_some((l, t, ri, b))
}

fn subtract_rect(r: (i32, i32, i32, i32), occ: (i32, i32, i32, i32)) -> Vec<(i32, i32, i32, i32)> {
    let il = r.0.max(occ.0);
    let it = r.1.max(occ.1);
    let ir = r.2.min(occ.2);
    let ib = r.3.min(occ.3);
    if il >= ir || it >= ib {
        return vec![r];
    }
    let mut out = Vec::with_capacity(4);
    if it > r.1 {
        out.push((r.0, r.1, r.2, it));
    }
    if ib < r.3 {
        out.push((r.0, ib, r.2, r.3));
    }
    if il > r.0 {
        out.push((r.0, it, il, ib));
    }
    if ir < r.2 {
        out.push((ir, it, r.2, ib));
    }
    out
}

fn subtract_occluders(
    target: (i32, i32, i32, i32),
    occluders: &[(i32, i32, i32, i32)],
) -> Vec<(i32, i32, i32, i32)> {
    let mut pieces = vec![target];
    for &occ in occluders {
        if pieces.is_empty() {
            break;
        }
        let mut next = Vec::with_capacity(pieces.len() * 2);
        for p in pieces {
            next.extend(subtract_rect(p, occ));
            if next.len() >= 64 {
                break;
            }
        }
        pieces = next;
    }
    pieces
}

fn is_window_excluded(win: &PrivacyWindow, patterns: &[String]) -> bool {
    crate::uia_tree::matches_exclude_pattern(&win.process_name, &win.title, patterns)
}

fn push_masked_app_label(list: &mut Vec<String>, name: String) {
    if !name.is_empty() && !list.iter().any(|x| x == &name) {
        list.push(name);
    }
}

fn filter_controls_with_privacy(
    ctrls: Vec<UiaControl>,
    outcome: &mut PrivacyMaskOutcome,
    windows: &[PrivacyWindow],
    exclude_patterns: &[String],
    private_app_hwnd: Option<isize>,
) -> Vec<UiaControl> {
    let locked_hwnd = private_app_hwnd.filter(|&h| h > 0);
    let mut excluded_hwnds: Vec<isize> = outcome.excluded_hwnds.clone();
    for win in windows {
        if win.hwnd != 0
            && is_window_excluded(win, exclude_patterns)
            && !excluded_hwnds.contains(&win.hwnd)
        {
            excluded_hwnds.push(win.hwnd);
        }
    }
    let before_len = ctrls.len();
    let kept: Vec<UiaControl> = ctrls
        .into_iter()
        .filter(|c| {
            if c.hwnd != 0 && excluded_hwnds.contains(&c.hwnd) {
                return false;
            }
            if let Some(locked) = locked_hwnd {
                if c.hwnd != 0 && c.hwnd != locked {
                    return false;
                }
                if c.hwnd == locked {
                    return true;
                }
            }
            let (l, t, r, b) = c.bbox_screen;
            let cx = l.saturating_add(r) / 2;
            let cy = t.saturating_add(b) / 2;
            !outcome
                .masked_screen_rects
                .iter()
                .any(|&(l, t, r, b)| cx >= l && cx < r && cy >= t && cy < b)
        })
        .collect();
    if kept.len() < before_len {
        outcome.privacy_redacted = true;
    }
    kept
}

#[allow(clippy::too_many_arguments)]
fn extract_and_filter_controls(
    hwnd: Option<isize>,
    timeout_ms: u64,
    max_controls: usize,
    origin_x: i32,
    origin_y: i32,
    frame_width: u32,
    frame_height: u32,
    parsed_controls: Option<Vec<UiaControl>>,
    windows: &[PrivacyWindow],
    eff_excludes: &[String],
    eff_private: Option<isize>,
    outcome: &mut PrivacyMaskOutcome,
) -> Result<Vec<UiaControl>, String> {
    let ctrls = match parsed_controls {
        Some(c) => c,
        None => {
            let snap = crate::uia_tree::extract_uia_tree_with_privacy_rust(
                hwnd,
                timeout_ms,
                max_controls,
                DEFAULT_MAX_DEPTH,
                origin_x,
                origin_y,
                frame_width,
                frame_height,
                eff_private,
                Some(eff_excludes),
            )?;
            if snap.excluded_redacted {
                outcome.privacy_redacted = true;
                let label = if !snap.process_name.is_empty() {
                    snap.process_name
                } else {
                    snap.window_title
                };
                push_masked_app_label(&mut outcome.masked_apps, label);
            }
            snap.controls
        }
    };
    Ok(filter_controls_with_privacy(
        ctrls,
        outcome,
        windows,
        eff_excludes,
        eff_private,
    ))
}

fn paint_matte_mask_bgra(bgra: &mut [u8], w: usize, h: usize, rect: (i32, i32, i32, i32)) {
    let Some((x0, y0, x1, y1)) = clip_rect(rect, (0, 0, w as i32, h as i32)) else {
        return;
    };
    for y in y0..y1 {
        let row_start = (y as usize * w + x0 as usize) * 4;
        let row_end = (y as usize * w + x1 as usize) * 4;
        for px in bgra[row_start..row_end].chunks_exact_mut(4) {
            px.copy_from_slice(&MASK_MATTE_BGRA);
        }
    }
    let rw = x1 - x0;
    let rh = y1 - y0;
    if rw >= 52 && rh >= 18 {
        let label = "MASKED";
        let text_w = (label.len() as i32) * 6 - 1;
        let text_h = 7;
        let start_x = x0 + (rw - text_w) / 2;
        let start_y = y0 + (rh - text_h) / 2;
        for (idx, ch) in label.chars().enumerate() {
            if let Some(rows) = masked_glyph_bits(ch) {
                let gx = start_x + (idx as i32) * 6;
                for (dy, bits) in rows.iter().enumerate() {
                    for dx in 0..5i32 {
                        if (bits & (1u8 << (4 - dx))) != 0 {
                            let px_x = gx + dx;
                            let px_y = start_y + dy as i32;
                            if px_x >= x0 && px_x < x1 && px_y >= y0 && px_y < y1 {
                                let off = (px_y as usize * w + px_x as usize) * 4;
                                bgra[off..off + 4].copy_from_slice(&MASK_TAG_BGRA);
                            }
                        }
                    }
                }
            }
        }
    }
}

/// Apply Exclusion List + Single-App Private Mode masks directly to raw BGRA pixels before encoding.
pub fn apply_privacy_masks_to_bgra(
    bgra: &mut [u8],
    w: usize,
    h: usize,
    origin_x: i32,
    origin_y: i32,
    windows: &[PrivacyWindow],
    exclude_patterns: &[String],
    private_app_hwnd: Option<isize>,
) -> PrivacyMaskOutcome {
    let mut outcome = PrivacyMaskOutcome::default();
    if w == 0 || h == 0 || bgra.len() != w * h * 4 {
        return outcome;
    }
    let frame_bounds = (0i32, 0i32, w as i32, h as i32);
    fn to_frame_bounds(r: (i32, i32, i32, i32), ox: i32, oy: i32, fb: (i32, i32, i32, i32)) -> Option<(i32, i32, i32, i32)> {
        clip_rect((r.0 - ox, r.1 - oy, r.2 - ox, r.3 - oy), fb)
    }
    let to_frame = |r: (i32, i32, i32, i32)| to_frame_bounds(r, origin_x, origin_y, frame_bounds);

    if let Some(locked_hwnd) = private_app_hwnd.filter(|&v| v > 0) {
        let locked_win = windows.iter().find(|win| win.hwnd == locked_hwnd);
        let locked_frame_rect = locked_win.and_then(|win| to_frame(win.rect));
        match locked_frame_rect {
            Some(lr) => {
                for strip in subtract_rect(frame_bounds, lr) {
                    paint_matte_mask_bgra(bgra, w, h, strip);
                    outcome.masked_screen_rects.push((
                        strip.0 + origin_x,
                        strip.1 + origin_y,
                        strip.2 + origin_x,
                        strip.3 + origin_y,
                    ));
                    outcome.privacy_redacted = true;
                }
            }
            None => {
                paint_matte_mask_bgra(bgra, w, h, frame_bounds);
                outcome.masked_screen_rects.push((
                    origin_x,
                    origin_y,
                    origin_x + w as i32,
                    origin_y + h as i32,
                ));
                outcome.privacy_redacted = true;
            }
        }
        if outcome.privacy_redacted {
            for win in windows {
                if win.hwnd != locked_hwnd {
                    if win.hwnd != 0 && !outcome.excluded_hwnds.contains(&win.hwnd) {
                        outcome.excluded_hwnds.push(win.hwnd);
                    }
                    if to_frame(win.rect).is_some() {
                        let label = if !win.process_name.is_empty() {
                            win.process_name.clone()
                        } else {
                            win.title.clone()
                        };
                        push_masked_app_label(&mut outcome.masked_apps, label);
                    }
                }
            }
            if outcome.masked_apps.is_empty() {
                push_masked_app_label(&mut outcome.masked_apps, "OUTSIDE_PRIVATE_APP".to_string());
            }
        }
    }

    let mut occluders: Vec<(i32, i32, i32, i32)> = Vec::new();
    for win in windows {
        let Some(frect) = to_frame(win.rect) else {
            continue;
        };
        if is_window_excluded(win, exclude_patterns) {
            if win.hwnd != 0 && !outcome.excluded_hwnds.contains(&win.hwnd) {
                outcome.excluded_hwnds.push(win.hwnd);
            }
            let visible = subtract_occluders(frect, &occluders);
            if !visible.is_empty() {
                for piece in visible {
                    paint_matte_mask_bgra(bgra, w, h, piece);
                    outcome.masked_screen_rects.push((
                        piece.0 + origin_x,
                        piece.1 + origin_y,
                        piece.2 + origin_x,
                        piece.3 + origin_y,
                    ));
                }
                outcome.privacy_redacted = true;
                let label = if !win.process_name.is_empty() {
                    win.process_name.clone()
                } else {
                    win.title.clone()
                };
                push_masked_app_label(&mut outcome.masked_apps, label);
            }
        }
        // Only genuinely opaque solid windows may occlude excluded content beneath them.
        if win.is_opaque_occluder {
            occluders.push(frect);
        }
    }

    outcome
}

#[cfg(windows)]
fn enumerate_visible_windows_win32() -> Vec<PrivacyWindow> {
    use core::ffi::c_void;
    use windows::Win32::Foundation::{COLORREF, CloseHandle, HWND, LPARAM, RECT};
    use windows::Win32::Graphics::Dwm::{
        DWMWA_CLOAKED, DWMWA_EXTENDED_FRAME_BOUNDS, DwmGetWindowAttribute,
    };
    use windows::Win32::System::Threading::{
        OpenProcess, PROCESS_NAME_WIN32, PROCESS_QUERY_LIMITED_INFORMATION,
        QueryFullProcessImageNameW,
    };
    use windows::Win32::UI::WindowsAndMessaging::{
        EnumWindows, GWL_EXSTYLE, GetClassNameW, GetLayeredWindowAttributes, GetWindowLongW,
        GetWindowRect, GetWindowTextLengthW, GetWindowTextW, GetWindowThreadProcessId, IsIconic,
        IsWindowVisible, LAYERED_WINDOW_ATTRIBUTES_FLAGS, LWA_ALPHA, LWA_COLORKEY, WS_EX_LAYERED,
    };
    use windows::core::{BOOL, PWSTR};

    struct EnumCtx {
        windows: Vec<PrivacyWindow>,
    }

    unsafe extern "system" fn enum_proc(hwnd: HWND, lparam: LPARAM) -> BOOL {
        let ctx = unsafe { &mut *(lparam.0 as *mut EnumCtx) };
        unsafe {
            if !IsWindowVisible(hwnd).as_bool() || IsIconic(hwnd).as_bool() {
                return BOOL(1);
            }
            let mut cloaked: u32 = 0;
            if DwmGetWindowAttribute(
                hwnd,
                DWMWA_CLOAKED,
                &mut cloaked as *mut u32 as *mut c_void,
                std::mem::size_of::<u32>() as u32,
            )
            .is_ok()
                && cloaked != 0
            {
                return BOOL(1);
            }

            let mut cls_buf = [0u16; 64];
            let cls_len = GetClassNameW(hwnd, &mut cls_buf);
            if cls_len > 0 {
                let cls_name = String::from_utf16_lossy(&cls_buf[..cls_len as usize]);
                if cls_name.starts_with("Sushi") {
                    return BOOL(1);
                }
            }

            let mut rect = RECT::default();
            let dwm_ok = DwmGetWindowAttribute(
                hwnd,
                DWMWA_EXTENDED_FRAME_BOUNDS,
                &mut rect as *mut RECT as *mut c_void,
                std::mem::size_of::<RECT>() as u32,
            )
            .is_ok();
            if !dwm_ok && GetWindowRect(hwnd, &mut rect).is_err() {
                return BOOL(1);
            }
            if rect.right <= rect.left || rect.bottom <= rect.top {
                return BOOL(1);
            }

            let mut pid = 0u32;
            let _ = GetWindowThreadProcessId(hwnd, Some(&mut pid));
            let process_name = if pid != 0 {
                if let Ok(hproc) = OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, false, pid) {
                    let mut buf = [0u16; 512];
                    let mut sz = buf.len() as u32;
                    let ok = QueryFullProcessImageNameW(
                        hproc,
                        PROCESS_NAME_WIN32,
                        PWSTR(buf.as_mut_ptr()),
                        &mut sz,
                    )
                    .is_ok();
                    let _ = CloseHandle(hproc);
                    if ok && sz > 0 {
                        let full = String::from_utf16_lossy(&buf[..sz as usize]);
                        full.rsplit(['\\', '/']).next().unwrap_or("").to_string()
                    } else {
                        String::new()
                    }
                } else {
                    String::new()
                }
            } else {
                String::new()
            };

            let tlen = GetWindowTextLengthW(hwnd);
            let title = if tlen > 0 {
                let mut tbuf = vec![0u16; (tlen as usize) + 2];
                let copied = GetWindowTextW(hwnd, &mut tbuf);
                if copied > 0 {
                    String::from_utf16_lossy(&tbuf[..copied as usize])
                        .trim()
                        .to_string()
                } else {
                    String::new()
                }
            } else {
                String::new()
            };

            let ex_style = GetWindowLongW(hwnd, GWL_EXSTYLE) as u32;
            let layered_opaque = if (ex_style & WS_EX_LAYERED.0) != 0 {
                let mut ck = COLORREF(0);
                let mut alpha = 0u8;
                let mut flags = LAYERED_WINDOW_ATTRIBUTES_FLAGS(0);
                GetLayeredWindowAttributes(
                    hwnd,
                    Some(&mut ck),
                    Some(&mut alpha),
                    Some(&mut flags),
                )
                .is_ok()
                    && (flags.0 & LWA_ALPHA.0) != 0
                    && alpha == 255
                    && (flags.0 & LWA_COLORKEY.0) == 0
            } else {
                true
            };
            let is_opaque_occluder = is_window_opaque_occluder(ex_style, layered_opaque);

            ctx.windows.push(PrivacyWindow {
                hwnd: hwnd.0 as isize,
                process_name,
                title,
                rect: (rect.left, rect.top, rect.right, rect.bottom),
                is_opaque_occluder,
            });
        }
        BOOL(1)
    }

    let _dpi = DpiAwarenessGuard::per_monitor_v2();
    let mut ctx = EnumCtx {
        windows: Vec::with_capacity(64),
    };
    unsafe {
        let _ = EnumWindows(Some(enum_proc), LPARAM(&mut ctx as *mut EnumCtx as isize));
    }
    ctx.windows
}

#[cfg(not(windows))]
fn enumerate_visible_windows_win32() -> Vec<PrivacyWindow> {
    Vec::new()
}

fn parse_privacy_windows_py(obj: &Bound<'_, PyAny>) -> PyResult<Vec<PrivacyWindow>> {
    let mut out = Vec::new();
    for item in obj.try_iter()? {
        let item = item?;
        if let Ok((hwnd, proc_name, title, rect, is_opaque_occluder)) =
            item.extract::<(isize, String, String, (i32, i32, i32, i32), bool)>()
        {
            out.push(PrivacyWindow {
                hwnd,
                process_name: proc_name,
                title,
                rect,
                is_opaque_occluder,
            });
        } else {
            let (hwnd, proc_name, title, rect): (isize, String, String, (i32, i32, i32, i32)) =
                item.extract()?;
            out.push(PrivacyWindow {
                hwnd,
                process_name: proc_name,
                title,
                rect,
                is_opaque_occluder: true,
            });
        }
    }
    Ok(out)
}

struct StreamerInner {
    cfg: [usize; 4], // [max_w, max_h, quality, max_bytes]
    has_prev: bool,
    prev_hash: u64,
    last_size: (usize, usize),
    rgb_buf: Vec<u8>,
    jpeg_buf: Vec<u8>,
    gdi: [usize; 6], // [hdc_mem, hbmp, old_obj, bits_ptr, width, height]
}

impl StreamerInner {
    fn new(max_w: usize, max_h: usize, quality: u8, max_bytes: usize) -> Self {
        Self {
            cfg: [
                max_w.clamp(160, 1920),
                max_h.clamp(90, 1080),
                quality.clamp(20, 95) as usize,
                max_bytes.clamp(8192, 524288),
            ],
            has_prev: false,
            prev_hash: 0,
            last_size: (0, 0),
            rgb_buf: Vec::new(),
            jpeg_buf: Vec::new(),
            gdi: [0; 6],
        }
    }

    #[cfg(windows)]
    fn release_gdi(&mut self) {
        use core::ffi::c_void;
        use windows::Win32::Graphics::Gdi::{DeleteDC, DeleteObject, HDC, HGDIOBJ, SelectObject};
        if self.gdi[0] != 0 {
            let hdc = HDC(self.gdi[0] as *mut c_void);
            // SAFETY: Restoring original bitmap and deleting owned DIBSection + memory DC.
            unsafe {
                if self.gdi[2] != 0 {
                    let _ = SelectObject(hdc, HGDIOBJ(self.gdi[2] as *mut c_void));
                }
                if self.gdi[1] != 0 {
                    let _ = DeleteObject(HGDIOBJ(self.gdi[1] as *mut c_void));
                }
                let _ = DeleteDC(hdc);
            }
        }
        self.gdi = [0; 6];
    }

    #[cfg(not(windows))]
    fn release_gdi(&mut self) {}

    fn process_bgra(&mut self, bgra: &[u8], w: usize, h: usize) -> Result<bool, String> {
        let need = w
            .checked_mul(h)
            .and_then(|p| p.checked_mul(4))
            .unwrap_or(usize::MAX);
        if w == 0 || h == 0 || bgra.len() < need {
            return Err("ValueError: invalid BGRA dimensions or buffer length".to_string());
        }
        let hash = compute_tile_block_hash_u64(bgra, w, h);
        if self.has_prev && self.last_size == (w, h) && hash == self.prev_hash {
            return Ok(false);
        }
        let (mut dw, mut dh) = fit_dimensions(w, h, self.cfg[0], self.cfg[1]);
        'outer: loop {
            downscale_bgra_to_rgb_into(bgra, w, h, dw, dh, &mut self.rgb_buf)?;
            for q in [self.cfg[2] as u8, 56, 42, 30] {
                self.jpeg_buf.clear();
                let mut enc = Encoder::new(&mut self.jpeg_buf, q);
                enc.set_sampling_factor(SamplingFactor::R_4_2_0);
                enc.encode(&self.rgb_buf, dw as u16, dh as u16, ColorType::Rgb)
                    .map_err(|e| format!("JPEG failed: {e}"))?;
                if self.jpeg_buf.len() <= self.cfg[3] {
                    break 'outer;
                }
            }
            if dw <= 160 || dh <= 90 {
                break;
            }
            (dw, dh) = ((dw * 3 / 4).max(160), (dh * 3 / 4).max(90));
        }
        (self.has_prev, self.prev_hash, self.last_size) = (true, hash, (w, h));
        Ok(true)
    }

    #[cfg(windows)]
    fn capture_and_process(&mut self) -> Result<bool, String> {
        use core::ffi::c_void;
        use windows::Win32::Graphics::Gdi::*;
        use windows::Win32::UI::WindowsAndMessaging::{GetSystemMetrics, SM_CXSCREEN, SM_CYSCREEN};
        // SAFETY: Querying primary screen size and borrowing screen DC for BitBlt capture.
        let (w, h, scr) = unsafe {
            (
                GetSystemMetrics(SM_CXSCREEN),
                GetSystemMetrics(SM_CYSCREEN),
                GetDC(None),
            )
        };
        if w <= 0 || h <= 0 || scr.is_invalid() {
            if !scr.is_invalid() {
                // SAFETY: Releasing borrowed screen DC on invalid dimensions.
                unsafe {
                    let _ = ReleaseDC(None, scr);
                }
            }
            return Err(format!("Win32 screen capture unavailable ({w}x{h})"));
        }
        let (width, height) = (w as usize, h as usize);
        if self.gdi[0] == 0 || self.gdi[4] != width || self.gdi[5] != height {
            self.release_gdi();
            let bmi = BITMAPINFO {
                bmiHeader: BITMAPINFOHEADER {
                    biSize: 40,
                    biWidth: w,
                    biHeight: -h,
                    biPlanes: 1,
                    biBitCount: 32,
                    ..Default::default()
                },
                ..Default::default()
            };
            let mut bits: *mut c_void = core::ptr::null_mut();
            // SAFETY: Allocating memory DC + top-down DIBSection compatible with `scr`.
            let alloc = unsafe {
                let mem = CreateCompatibleDC(Some(scr));
                let bmp = (!mem.is_invalid())
                    .then(|| {
                        CreateDIBSection(Some(mem), &bmi, DIB_RGB_COLORS, &mut bits, None, 0).ok()
                    })
                    .flatten();
                match bmp {
                    Some(b) if !bits.is_null() => {
                        let old = SelectObject(mem, HGDIOBJ(b.0));
                        if old.is_invalid() {
                            let _ = (DeleteObject(HGDIOBJ(b.0)), DeleteDC(mem));
                            None
                        } else {
                            Some([
                                mem.0 as usize,
                                b.0 as usize,
                                old.0 as usize,
                                bits as usize,
                                width,
                                height,
                            ])
                        }
                    }
                    _ => {
                        if let Some(b) = bmp {
                            let _ = DeleteObject(HGDIOBJ(b.0));
                        }
                        if !mem.is_invalid() {
                            let _ = DeleteDC(mem);
                        }
                        None
                    }
                }
            };
            let Some(handles) = alloc else {
                // SAFETY: Releasing borrowed screen DC after DIBSection failure.
                unsafe {
                    let _ = ReleaseDC(None, scr);
                }
                return Err("Win32 DIBSection allocation failed".to_string());
            };
            self.gdi = handles;
        }
        let hdc = HDC(self.gdi[0] as *mut c_void);
        // SAFETY: Blitting primary screen into owned DIBSection and releasing `scr`.
        let blt = unsafe {
            let r = BitBlt(hdc, 0, 0, w, h, Some(scr), 0, 0, SRCCOPY);
            let _ = ReleaseDC(None, scr);
            r
        };
        blt.map_err(|e| format!("Win32 BitBlt failed: {e}"))?;
        let tmp_rgb = std::mem::take(&mut self.rgb_buf);
        let tmp_jpg = std::mem::take(&mut self.jpeg_buf);
        let (ptr, len) = (self.gdi[3] as *const u8, width * height * 4);
        // SAFETY: `ptr` points to our owned `width * height * 4` DIBSection locked by Mutex.
        let slice = unsafe { std::slice::from_raw_parts(ptr, len) };
        let (has_p, prev_h, last_s) = (self.has_prev, self.prev_hash, self.last_size);
        let mut tmp = StreamerInner {
            cfg: self.cfg,
            has_prev: has_p,
            prev_hash: prev_h,
            last_size: last_s,
            rgb_buf: tmp_rgb,
            jpeg_buf: tmp_jpg,
            gdi: [0; 6],
        };
        let res = tmp.process_bgra(slice, width, height);
        (self.has_prev, self.prev_hash, self.last_size) =
            (tmp.has_prev, tmp.prev_hash, tmp.last_size);
        self.rgb_buf = std::mem::take(&mut tmp.rgb_buf);
        self.jpeg_buf = std::mem::take(&mut tmp.jpeg_buf);
        res
    }

    #[cfg(not(windows))]
    fn capture_and_process(&mut self) -> Result<bool, String> {
        Err("Windows required".to_string())
    }
}

impl Drop for StreamerInner {
    fn drop(&mut self) {
        self.release_gdi();
    }
}

#[cfg(windows)]
struct DpiAwarenessGuard {
    prev: windows::Win32::UI::HiDpi::DPI_AWARENESS_CONTEXT,
}

#[cfg(windows)]
impl DpiAwarenessGuard {
    fn per_monitor_v2() -> Self {
        use windows::Win32::UI::HiDpi::{
            DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2, SetThreadDpiAwarenessContext,
        };
        // SAFETY: Temporarily switching calling thread to Per-Monitor v2 DPI awareness.
        let prev = unsafe { SetThreadDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2) };
        Self { prev }
    }
}

#[cfg(windows)]
impl Drop for DpiAwarenessGuard {
    fn drop(&mut self) {
        if !self.prev.is_invalid() {
            // SAFETY: Restoring previous thread DPI awareness context.
            unsafe {
                let _ = windows::Win32::UI::HiDpi::SetThreadDpiAwarenessContext(self.prev);
            }
        }
    }
}

struct CapturedBgraRegion {
    bgra: Vec<u8>,
    origin_x: i32,
    origin_y: i32,
    width: usize,
    height: usize,
    full_width: usize,
    full_height: usize,
}

#[cfg(windows)]
fn capture_desktop_bgra_region(
    crop: Option<(i32, i32, i32, i32)>,
) -> Result<CapturedBgraRegion, String> {
    use core::ffi::c_void;
    use windows::Win32::Graphics::Gdi::*;
    use windows::Win32::UI::WindowsAndMessaging::{
        GetSystemMetrics, SM_CXSCREEN, SM_CXVIRTUALSCREEN, SM_CYSCREEN, SM_CYVIRTUALSCREEN,
        SM_XVIRTUALSCREEN, SM_YVIRTUALSCREEN,
    };

    let _dpi_guard = DpiAwarenessGuard::per_monitor_v2();

    // SAFETY: Querying virtual screen bounds and borrowing desktop DC.
    let (mut vx, mut vy, mut vw, mut vh) = unsafe {
        (
            GetSystemMetrics(SM_XVIRTUALSCREEN),
            GetSystemMetrics(SM_YVIRTUALSCREEN),
            GetSystemMetrics(SM_CXVIRTUALSCREEN),
            GetSystemMetrics(SM_CYVIRTUALSCREEN),
        )
    };
    if vw <= 0 || vh <= 0 {
        vx = 0;
        vy = 0;
        // SAFETY: Fallback primary screen dimensions.
        unsafe {
            vw = GetSystemMetrics(SM_CXSCREEN);
            vh = GetSystemMetrics(SM_CYSCREEN);
        }
    }
    if vw <= 0 || vh <= 0 {
        return Err(format!("Win32 screen capture unavailable ({vw}x{vh})"));
    }

    let (cap_x, cap_y, cap_w, cap_h) = match crop {
        Some((rx, ry, rw, rh)) => {
            if rw <= 0 || rh <= 0 {
                return Err("ValueError: zoom_region width and height must be > 0".to_string());
            }
            let x0 = rx.max(vx).min(vx + vw);
            let y0 = ry.max(vy).min(vy + vh);
            let x1 = rx.saturating_add(rw).max(vx).min(vx + vw);
            let y1 = ry.saturating_add(rh).max(vy).min(vy + vh);
            let cw = x1 - x0;
            let ch = y1 - y0;
            if cw <= 0 || ch <= 0 {
                return Err(
                    "ValueError: zoom_region lies outside desktop bounds".to_string()
                );
            }
            (x0, y0, cw, ch)
        }
        None => (vx, vy, vw, vh),
    };

    // SAFETY: Borrows screen DC (`GetDC(None)`) and cleans up all GDI handles cleanly on every path.
    unsafe {
        let scr = GetDC(None);
        if scr.is_invalid() {
            return Err("Win32 GetDC(None) returned null".to_string());
        }
        let mem = CreateCompatibleDC(Some(scr));
        if mem.is_invalid() {
            let _ = ReleaseDC(None, scr);
            return Err("Win32 CreateCompatibleDC failed".to_string());
        }
        let bmi = BITMAPINFO {
            bmiHeader: BITMAPINFOHEADER {
                biSize: 40,
                biWidth: cap_w,
                biHeight: -cap_h,
                biPlanes: 1,
                biBitCount: 32,
                ..Default::default()
            },
            ..Default::default()
        };
        let mut bits: *mut c_void = core::ptr::null_mut();
        let Ok(bmp) = CreateDIBSection(Some(mem), &bmi, DIB_RGB_COLORS, &mut bits, None, 0) else {
            let _ = DeleteDC(mem);
            let _ = ReleaseDC(None, scr);
            return Err("Win32 CreateDIBSection failed".to_string());
        };
        if bits.is_null() {
            let _ = DeleteObject(HGDIOBJ(bmp.0));
            let _ = DeleteDC(mem);
            let _ = ReleaseDC(None, scr);
            return Err("Win32 CreateDIBSection returned null bits pointer".to_string());
        }
        let old = SelectObject(mem, HGDIOBJ(bmp.0));
        if old.is_invalid() {
            let _ = DeleteObject(HGDIOBJ(bmp.0));
            let _ = DeleteDC(mem);
            let _ = ReleaseDC(None, scr);
            return Err("Win32 SelectObject failed".to_string());
        }

        let blt = BitBlt(mem, 0, 0, cap_w, cap_h, Some(scr), cap_x, cap_y, SRCCOPY);
        let byte_len = (cap_w as usize) * (cap_h as usize) * 4;
        let bgra = if blt.is_ok() {
            std::slice::from_raw_parts(bits as *const u8, byte_len).to_vec()
        } else {
            Vec::new()
        };

        let _ = SelectObject(mem, old);
        let _ = DeleteObject(HGDIOBJ(bmp.0));
        let _ = DeleteDC(mem);
        let _ = ReleaseDC(None, scr);
        blt.map_err(|e| format!("Win32 BitBlt failed: {e}"))?;

        Ok(CapturedBgraRegion {
            bgra,
            origin_x: cap_x,
            origin_y: cap_y,
            width: cap_w as usize,
            height: cap_h as usize,
            full_width: vw as usize,
            full_height: vh as usize,
        })
    }
}

#[cfg(not(windows))]
fn capture_desktop_bgra_region(
    _crop: Option<(i32, i32, i32, i32)>,
) -> Result<CapturedBgraRegion, String> {
    Err("Windows required".to_string())
}

fn fit_dimensions(sw: usize, sh: usize, mw: usize, mh: usize) -> (usize, usize) {
    if sw <= mw && sh <= mh {
        (sw, sh)
    } else if sw * mh >= sh * mw {
        (mw, ((sh * mw + sw / 2) / sw).clamp(1, mh))
    } else {
        (((sw * mh + sh / 2) / sh).clamp(1, mw), mh)
    }
}

struct SomComposeConfig {
    origin_x: i32,
    origin_y: i32,
    max_width: usize,
    max_height: usize,
    image_format: String,
    quality: u8,
    has_prev: bool,
    prev_hash: u64,
    masked_apps: Vec<String>,
    privacy_redacted: bool,
}

struct SomComposeOutput {
    raw_frame: Vec<u8>,
    som_frame: Vec<u8>,
    frame_hash: u64,
    frame_unchanged: bool,
    width: usize,
    height: usize,
    source_width: usize,
    source_height: usize,
    origin_x: i32,
    origin_y: i32,
    image_format: String,
    controls: Vec<UiaControl>,
    controls_text: String,
    badge_rects: Vec<(u32, i32, i32, i32, i32)>,
    masked_apps: Vec<String>,
    privacy_redacted: bool,
}

fn compose_som_on_bgra(
    bgra: &[u8],
    src_w: usize,
    src_h: usize,
    mut controls: Vec<UiaControl>,
    cfg: &SomComposeConfig,
) -> Result<SomComposeOutput, String> {
    if src_w == 0 || src_h == 0 {
        return Err("ValueError: source width and height must be > 0".to_string());
    }
    let need = src_w
        .checked_mul(src_h)
        .and_then(|v| v.checked_mul(4))
        .ok_or_else(|| "ValueError: frame size overflow".to_string())?;
    if bgra.len() != need {
        return Err(format!(
            "ValueError: bgra length {} does not match {}x{}x4",
            bgra.len(),
            src_w,
            src_h
        ));
    }

    let frame_hash = compute_xxh64(bgra, 0);
    let frame_unchanged = cfg.has_prev && cfg.prev_hash == frame_hash;
    let (dst_w, dst_h) = fit_dimensions(
        src_w,
        src_h,
        cfg.max_width.clamp(16, 4096),
        cfg.max_height.clamp(16, 4096),
    );

    let mut raw_rgb = Vec::new();
    if dst_w == src_w && dst_h == src_h {
        bgra_to_rgb_region(bgra, src_w, src_h, 0, 0, src_w, src_h, &mut raw_rgb)?;
    } else {
        downscale_bgra_to_rgb_into(bgra, src_w, src_h, dst_w, dst_h, &mut raw_rgb)?;
    }

    let (raw_frame, fmt_used) =
        encode_frame_rgb(&raw_rgb, dst_w, dst_h, &cfg.image_format, cfg.quality)?;

    let frame_right = cfg.origin_x.saturating_add(src_w as i32);
    let frame_bottom = cfg.origin_y.saturating_add(src_h as i32);
    let mut som_boxes = Vec::with_capacity(controls.len());
    for ctrl in &mut controls {
        ctrl.bbox_normalized = normalize_bbox(
            ctrl.bbox_screen,
            cfg.origin_x,
            cfg.origin_y,
            src_w as u32,
            src_h as u32,
        );
        let (bl, bt, br, bb) = ctrl.bbox_screen;
        if br <= cfg.origin_x || bl >= frame_right || bb <= cfg.origin_y || bt >= frame_bottom {
            continue;
        }
        let rl = (bl - cfg.origin_x) as i64;
        let rt = (bt - cfg.origin_y) as i64;
        let rr = (br - cfg.origin_x) as i64;
        let rb = (bb - cfg.origin_y) as i64;
        som_boxes.push(SomBox {
            id: ctrl.id,
            left: ((rl * dst_w as i64) / src_w as i64) as i32,
            top: ((rt * dst_h as i64) / src_h as i64) as i32,
            right: ((rr * dst_w as i64) / src_w as i64) as i32,
            bottom: ((rb * dst_h as i64) / src_h as i64) as i32,
        });
    }

    let mut som_rgb = raw_rgb;
    let badge_rects = draw_som_overlay(&mut som_rgb, dst_w, dst_h, &som_boxes);
    let (som_frame, _) = encode_frame_rgb(&som_rgb, dst_w, dst_h, fmt_used, cfg.quality)?;
    let controls_text = format_controls_table_rust(&controls);

    Ok(SomComposeOutput {
        raw_frame,
        som_frame,
        frame_hash,
        frame_unchanged,
        width: dst_w,
        height: dst_h,
        source_width: src_w,
        source_height: src_h,
        origin_x: cfg.origin_x,
        origin_y: cfg.origin_y,
        image_format: fmt_used.to_string(),
        controls,
        controls_text,
        badge_rects,
        masked_apps: cfg.masked_apps.clone(),
        privacy_redacted: cfg.privacy_redacted,
    })
}

struct ZoomComposeOutput {
    frame_bytes: Vec<u8>,
    raw_crop_bytes: Vec<u8>,
    frame_hash: u64,
    crop_x: i32,
    crop_y: i32,
    width: usize,
    height: usize,
    source_width: usize,
    source_height: usize,
    image_format: String,
    controls: Vec<UiaControl>,
    controls_text: String,
    badge_rects: Vec<(u32, i32, i32, i32, i32)>,
    masked_apps: Vec<String>,
    privacy_redacted: bool,
}

#[allow(clippy::too_many_arguments)]
fn compose_zoom_from_crop_bgra(
    crop_bgra: &[u8],
    crop_x: i32,
    crop_y: i32,
    crop_w: usize,
    crop_h: usize,
    src_w: usize,
    src_h: usize,
    controls: Vec<UiaControl>,
    include_som: bool,
    image_format: &str,
    quality: u8,
) -> Result<ZoomComposeOutput, String> {
    let mut raw_rgb = Vec::new();
    bgra_to_rgb_region(crop_bgra, crop_w, crop_h, 0, 0, crop_w, crop_h, &mut raw_rgb)?;
    let frame_hash = compute_xxh64(crop_bgra, 0);
    let (raw_crop_bytes, fmt_used) =
        encode_frame_rgb(&raw_rgb, crop_w, crop_h, image_format, quality)?;

    let crop_right = crop_x.saturating_add(crop_w as i32);
    let crop_bottom = crop_y.saturating_add(crop_h as i32);
    let mut filtered = Vec::new();
    let mut som_boxes = Vec::new();

    for mut ctrl in controls {
        let (bl, bt, br, bb) = ctrl.bbox_screen;
        if br <= crop_x || bl >= crop_right || bb <= crop_y || bt >= crop_bottom {
            continue;
        }
        ctrl.bbox_normalized = normalize_bbox(
            ctrl.bbox_screen,
            crop_x,
            crop_y,
            crop_w as u32,
            crop_h as u32,
        );
        som_boxes.push(SomBox {
            id: ctrl.id,
            left: bl - crop_x,
            top: bt - crop_y,
            right: br - crop_x,
            bottom: bb - crop_y,
        });
        filtered.push(ctrl);
    }

    let (frame_bytes, badge_rects) = if include_som && !som_boxes.is_empty() {
        let mut som_rgb = raw_rgb;
        let badges = draw_som_overlay(&mut som_rgb, crop_w, crop_h, &som_boxes);
        let (encoded, _) = encode_frame_rgb(&som_rgb, crop_w, crop_h, fmt_used, quality)?;
        (encoded, badges)
    } else {
        (raw_crop_bytes.clone(), Vec::new())
    };
    let controls_text = format_controls_table_rust(&filtered);

    Ok(ZoomComposeOutput {
        frame_bytes,
        raw_crop_bytes,
        frame_hash,
        crop_x,
        crop_y,
        width: crop_w,
        height: crop_h,
        source_width: src_w,
        source_height: src_h,
        image_format: fmt_used.to_string(),
        controls: filtered,
        controls_text,
        badge_rects,
        masked_apps: Vec::new(),
        privacy_redacted: false,
    })
}

#[allow(clippy::too_many_arguments)]
fn compose_zoom_from_full_bgra(
    bgra: &[u8],
    src_w: usize,
    src_h: usize,
    origin_x: i32,
    origin_y: i32,
    req_x: i32,
    req_y: i32,
    req_w: i32,
    req_h: i32,
    controls: Vec<UiaControl>,
    include_som: bool,
    image_format: &str,
    quality: u8,
) -> Result<ZoomComposeOutput, String> {
    if src_w == 0 || src_h == 0 {
        return Err("ValueError: source width and height must be > 0".to_string());
    }
    if req_w <= 0 || req_h <= 0 {
        return Err("ValueError: zoom_region width and height must be > 0".to_string());
    }
    let need = src_w
        .checked_mul(src_h)
        .and_then(|v| v.checked_mul(4))
        .ok_or_else(|| "ValueError: frame size overflow".to_string())?;
    if bgra.len() != need {
        return Err(format!(
            "ValueError: bgra length {} does not match {}x{}x4",
            bgra.len(),
            src_w,
            src_h
        ));
    }

    let max_x = origin_x.saturating_add(src_w as i32);
    let max_y = origin_y.saturating_add(src_h as i32);
    let cx0 = req_x.max(origin_x).min(max_x);
    let cy0 = req_y.max(origin_y).min(max_y);
    let cx1 = req_x.saturating_add(req_w).max(origin_x).min(max_x);
    let cy1 = req_y.saturating_add(req_h).max(origin_y).min(max_y);
    let cw = (cx1 - cx0) as usize;
    let ch = (cy1 - cy0) as usize;
    if cw == 0 || ch == 0 {
        return Err("ValueError: zoom_region lies outside source frame bounds".to_string());
    }

    let lx = (cx0 - origin_x) as usize;
    let ly = (cy0 - origin_y) as usize;
    let mut crop_bgra = Vec::with_capacity(cw * ch * 4);
    for row in ly..(ly + ch) {
        let start = (row * src_w + lx) * 4;
        crop_bgra.extend_from_slice(&bgra[start..start + cw * 4]);
    }

    compose_zoom_from_crop_bgra(
        &crop_bgra,
        cx0,
        cy0,
        cw,
        ch,
        src_w,
        src_h,
        controls,
        include_som,
        image_format,
        quality,
    )
}

/// Combined raw + in-memory Set-of-Marks capture output exposed to Python.
#[pyclass(name = "SomCaptureResult")]
pub struct SomCaptureResult {
    #[pyo3(get)]
    pub raw_frame_bytes: Py<PyBytes>,
    #[pyo3(get)]
    pub som_frame_bytes: Py<PyBytes>,
    #[pyo3(get)]
    pub frame_hash: u64,
    #[pyo3(get)]
    pub frame_unchanged: bool,
    #[pyo3(get)]
    pub width: usize,
    #[pyo3(get)]
    pub height: usize,
    #[pyo3(get)]
    pub source_width: usize,
    #[pyo3(get)]
    pub source_height: usize,
    #[pyo3(get)]
    pub origin_x: i32,
    #[pyo3(get)]
    pub origin_y: i32,
    #[pyo3(get)]
    pub image_format: String,
    #[pyo3(get)]
    pub controls: Vec<UiaControl>,
    #[pyo3(get)]
    pub controls_text: String,
    #[pyo3(get)]
    pub badge_rects: Vec<(u32, i32, i32, i32, i32)>,
    #[pyo3(get)]
    pub masked_apps: Vec<String>,
    #[pyo3(get)]
    pub privacy_redacted: bool,
}

impl SomCaptureResult {
    fn from_output(py: Python<'_>, out: SomComposeOutput) -> Self {
        Self {
            raw_frame_bytes: PyBytes::new(py, &out.raw_frame).unbind(),
            som_frame_bytes: PyBytes::new(py, &out.som_frame).unbind(),
            frame_hash: out.frame_hash,
            frame_unchanged: out.frame_unchanged,
            width: out.width,
            height: out.height,
            source_width: out.source_width,
            source_height: out.source_height,
            origin_x: out.origin_x,
            origin_y: out.origin_y,
            image_format: out.image_format,
            controls: out.controls,
            controls_text: out.controls_text,
            badge_rects: out.badge_rects,
            masked_apps: out.masked_apps,
            privacy_redacted: out.privacy_redacted,
        }
    }
}

/// 1:1 native-pixel region crop result with exact screen-space coordinate mapping helpers.
#[pyclass(name = "ZoomRegionResult")]
pub struct ZoomRegionResult {
    #[pyo3(get)]
    pub frame_bytes: Py<PyBytes>,
    #[pyo3(get)]
    pub raw_crop_bytes: Py<PyBytes>,
    #[pyo3(get)]
    pub frame_hash: u64,
    #[pyo3(get)]
    pub crop_x: i32,
    #[pyo3(get)]
    pub crop_y: i32,
    #[pyo3(get)]
    pub width: usize,
    #[pyo3(get)]
    pub height: usize,
    #[pyo3(get)]
    pub source_width: usize,
    #[pyo3(get)]
    pub source_height: usize,
    #[pyo3(get)]
    pub image_format: String,
    #[pyo3(get)]
    pub controls: Vec<UiaControl>,
    #[pyo3(get)]
    pub controls_text: String,
    #[pyo3(get)]
    pub badge_rects: Vec<(u32, i32, i32, i32, i32)>,
    #[pyo3(get)]
    pub masked_apps: Vec<String>,
    #[pyo3(get)]
    pub privacy_redacted: bool,
}

impl ZoomRegionResult {
    fn from_output(py: Python<'_>, out: ZoomComposeOutput) -> Self {
        Self {
            frame_bytes: PyBytes::new(py, &out.frame_bytes).unbind(),
            raw_crop_bytes: PyBytes::new(py, &out.raw_crop_bytes).unbind(),
            frame_hash: out.frame_hash,
            crop_x: out.crop_x,
            crop_y: out.crop_y,
            width: out.width,
            height: out.height,
            source_width: out.source_width,
            source_height: out.source_height,
            image_format: out.image_format,
            controls: out.controls,
            controls_text: out.controls_text,
            badge_rects: out.badge_rects,
            masked_apps: out.masked_apps,
            privacy_redacted: out.privacy_redacted,
        }
    }
}

#[pymethods]
impl ZoomRegionResult {
    /// Map a pixel coordinate `(local_x, local_y)` within this 1:1 crop back to screen space.
    #[pyo3(signature = (local_x, local_y))]
    fn map_local_to_screen(&self, local_x: i32, local_y: i32) -> (i32, i32) {
        let max_x = (self.width as i32 - 1).max(0);
        let max_y = (self.height as i32 - 1).max(0);
        (
            self.crop_x + local_x.clamp(0, max_x),
            self.crop_y + local_y.clamp(0, max_y),
        )
    }

    /// Map a normalized `[0.0, 1.0]` coordinate within this crop back to screen pixels.
    #[pyo3(signature = (nx, ny))]
    fn map_normalized_to_screen(&self, nx: f32, ny: f32) -> (i32, i32) {
        let px = (nx.clamp(0.0, 1.0) * (self.width as f32)).round() as i32;
        let py = (ny.clamp(0.0, 1.0) * (self.height as f32)).round() as i32;
        (self.crop_x + px, self.crop_y + py)
    }

    /// Map a local crop bounding box `(left, top, right, bottom)` back to screen pixels.
    #[pyo3(signature = (left, top, right, bottom))]
    fn map_local_bbox_to_screen(
        &self,
        left: i32,
        top: i32,
        right: i32,
        bottom: i32,
    ) -> (i32, i32, i32, i32) {
        (
            self.crop_x + left,
            self.crop_y + top,
            self.crop_x + right,
            self.crop_y + bottom,
        )
    }
}

/// Reusable zero-leak smart-diff desktop screen streamer backed by Win32 GDI `BitBlt`.
#[pyclass(name = "NativeScreenStreamer")]
pub struct NativeScreenStreamer {
    inner: Mutex<StreamerInner>,
    default_format: String,
    high_res_bounds: Mutex<(usize, usize, u8)>,
}

impl NativeScreenStreamer {
    fn lock_inner(&self) -> PyResult<MutexGuard<'_, StreamerInner>> {
        self.inner
            .lock()
            .map_err(|_| pyo3::exceptions::PyRuntimeError::new_err("lock"))
    }

    fn run_and_emit(
        &self,
        py: Python<'_>,
        work: impl FnOnce(&mut StreamerInner) -> Result<bool, String> + Send,
    ) -> PyResult<Option<Py<PyBytes>>> {
        let changed = py
            .detach(|| {
                let mut g = self
                    .inner
                    .lock()
                    .map_err(|_| "RuntimeError: lock".to_string())?;
                work(&mut g)
            })
            .map_err(crate::error)?;
        Ok(if changed {
            Some(PyBytes::new(py, &self.lock_inner()?.jpeg_buf).unbind())
        } else {
            None
        })
    }
}

#[pymethods]
impl NativeScreenStreamer {
    #[new]
    #[pyo3(signature = (max_width = 960, max_height = 540, quality = 72, max_jpeg_bytes = 61440))]
    fn new(max_width: usize, max_height: usize, quality: u8, max_jpeg_bytes: usize) -> Self {
        Self {
            inner: Mutex::new(StreamerInner::new(
                max_width,
                max_height,
                quality,
                max_jpeg_bytes,
            )),
            default_format: "jpeg".to_string(),
            high_res_bounds: Mutex::new((
                max_width.clamp(160, 4096),
                max_height.clamp(90, 4096),
                quality.clamp(20, 100),
            )),
        }
    }

    /// Construct a Stage 14 high-resolution streamer preset (sharp PNG or JPEG quality=90 up to 1920x1080+).
    #[staticmethod]
    #[pyo3(signature = (max_width = 1920, max_height = 1080, image_format = "png", quality = 90))]
    fn high_res(max_width: usize, max_height: usize, image_format: &str, quality: u8) -> PyResult<Self> {
        let fmt = image_format.trim().to_ascii_lowercase();
        if !matches!(fmt.as_str(), "png" | "jpeg" | "jpg") {
            return Err(pyo3::exceptions::PyValueError::new_err(format!(
                "unsupported image_format '{image_format}' (expected 'png' or 'jpeg')"
            )));
        }
        Ok(Self {
            inner: Mutex::new(StreamerInner::new(
                max_width.min(1920),
                max_height.min(1080),
                quality.clamp(20, 95),
                524288,
            )),
            default_format: if fmt == "jpg" { "jpeg".to_string() } else { fmt },
            high_res_bounds: Mutex::new((
                max_width.clamp(160, 4096),
                max_height.clamp(90, 4096),
                quality.clamp(1, 100),
            )),
        })
    }

    fn capture_if_changed(&self, py: Python<'_>) -> PyResult<Option<Py<PyBytes>>> {
        self.run_and_emit(py, |g| g.capture_and_process())
    }

    fn process_bgra_if_changed(
        &self,
        py: Python<'_>,
        bgra: &[u8],
        width: usize,
        height: usize,
    ) -> PyResult<Option<Py<PyBytes>>> {
        self.run_and_emit(py, |g| g.process_bgra(bgra, width, height))
    }

    /// Capture the desktop and composite Set-of-Marks in memory without mutating screen pixels.
    #[pyo3(signature = (controls = None, hwnd = None, timeout_ms = 150, max_controls = 250, image_format = None, quality = None, max_width = None, max_height = None, exclude_apps = None, private_app_hwnd = None))]
    #[allow(clippy::too_many_arguments)]
    fn capture_with_som(
        &self,
        py: Python<'_>,
        controls: Option<&Bound<'_, PyAny>>,
        hwnd: Option<isize>,
        timeout_ms: u64,
        max_controls: usize,
        image_format: Option<&str>,
        quality: Option<u8>,
        max_width: Option<usize>,
        max_height: Option<usize>,
        exclude_apps: Option<Vec<String>>,
        private_app_hwnd: Option<isize>,
    ) -> PyResult<SomCaptureResult> {
        let parsed_controls = match controls {
            Some(obj) if !obj.is_none() => Some(controls_from_py(obj)?),
            _ => None,
        };
        let (def_w, def_h, def_q) = *self
            .high_res_bounds
            .lock()
            .map_err(|_| pyo3::exceptions::PyRuntimeError::new_err("lock"))?;
        let eff_fmt = image_format.unwrap_or(&self.default_format).to_string();
        let eff_q = quality.unwrap_or(def_q);
        let eff_w = max_width.unwrap_or(def_w);
        let eff_h = max_height.unwrap_or(def_h);
        let eff_excludes = exclude_apps.unwrap_or_else(get_exclude_apps_rust);
        let eff_private = private_app_hwnd
            .filter(|&h| h > 0)
            .or_else(get_private_app_hwnd_rust);

        let (has_prev, prev_hash) = {
            let g = self.lock_inner()?;
            (g.has_prev, g.prev_hash)
        };

        let out = py
            .detach(move || {
                let mut cap = capture_desktop_bgra_region(None)?;
                let windows = enumerate_visible_windows_win32();
                let mut mask_outcome = apply_privacy_masks_to_bgra(
                    &mut cap.bgra,
                    cap.width,
                    cap.height,
                    cap.origin_x,
                    cap.origin_y,
                    &windows,
                    &eff_excludes,
                    eff_private,
                );
                let ctrls = extract_and_filter_controls(
                    hwnd,
                    timeout_ms,
                    max_controls.clamp(1, 500),
                    cap.origin_x,
                    cap.origin_y,
                    cap.width as u32,
                    cap.height as u32,
                    parsed_controls,
                    &windows,
                    &eff_excludes,
                    eff_private,
                    &mut mask_outcome,
                )?;
                let cfg = SomComposeConfig {
                    origin_x: cap.origin_x,
                    origin_y: cap.origin_y,
                    max_width: eff_w,
                    max_height: eff_h,
                    image_format: eff_fmt,
                    quality: eff_q,
                    has_prev,
                    prev_hash,
                    masked_apps: mask_outcome.masked_apps,
                    privacy_redacted: mask_outcome.privacy_redacted,
                };
                compose_som_on_bgra(&cap.bgra, cap.width, cap.height, ctrls, &cfg)
            })
            .map_err(crate::error)?;

        {
            let mut g = self.lock_inner()?;
            g.has_prev = true;
            g.prev_hash = out.frame_hash;
            g.last_size = (out.width, out.height);
        }
        Ok(SomCaptureResult::from_output(py, out))
    }

    /// Composite Set-of-Marks in memory over a supplied BGRA buffer and update stateful frame hash.
    #[pyo3(signature = (bgra, width, height, controls, image_format = None, quality = None, max_width = None, max_height = None, origin_x = 0, origin_y = 0, exclude_apps = None, private_app_hwnd = None, privacy_windows = None))]
    #[allow(clippy::too_many_arguments)]
    fn process_bgra_with_som(
        &self,
        py: Python<'_>,
        bgra: &[u8],
        width: usize,
        height: usize,
        controls: &Bound<'_, PyAny>,
        image_format: Option<&str>,
        quality: Option<u8>,
        max_width: Option<usize>,
        max_height: Option<usize>,
        origin_x: i32,
        origin_y: i32,
        exclude_apps: Option<Vec<String>>,
        private_app_hwnd: Option<isize>,
        privacy_windows: Option<&Bound<'_, PyAny>>,
    ) -> PyResult<SomCaptureResult> {
        let parsed_controls = controls_from_py(controls)?;
        let parsed_windows = match privacy_windows {
            Some(obj) if !obj.is_none() => Some(parse_privacy_windows_py(obj)?),
            _ => None,
        };
        let (def_w, def_h, def_q) = *self
            .high_res_bounds
            .lock()
            .map_err(|_| pyo3::exceptions::PyRuntimeError::new_err("lock"))?;
        let eff_fmt = image_format.unwrap_or(&self.default_format).to_string();
        let eff_q = quality.unwrap_or(def_q);
        let eff_w = max_width.unwrap_or(def_w);
        let eff_h = max_height.unwrap_or(def_h);
        let eff_excludes = exclude_apps.unwrap_or_else(get_exclude_apps_rust);
        let eff_private = private_app_hwnd
            .filter(|&h| h > 0)
            .or_else(get_private_app_hwnd_rust);

        let (has_prev, prev_hash) = {
            let g = self.lock_inner()?;
            (g.has_prev, g.prev_hash)
        };

        let out = py
            .detach(|| {
                let mut masked_bgra;
                let (buf_ref, mut mask_outcome, wins): (&[u8], PrivacyMaskOutcome, Vec<PrivacyWindow>) =
                    if parsed_windows.is_some() || eff_private.is_some() {
                        masked_bgra = bgra.to_vec();
                        let wins = parsed_windows.unwrap_or_default();
                        let outcome = apply_privacy_masks_to_bgra(
                            &mut masked_bgra,
                            width,
                            height,
                            origin_x,
                            origin_y,
                            &wins,
                            &eff_excludes,
                            eff_private,
                        );
                        (&masked_bgra, outcome, wins)
                    } else {
                        (bgra, PrivacyMaskOutcome::default(), Vec::new())
                    };
                let filtered_controls = filter_controls_with_privacy(
                    parsed_controls,
                    &mut mask_outcome,
                    &wins,
                    &eff_excludes,
                    eff_private,
                );
                let cfg = SomComposeConfig {
                    origin_x,
                    origin_y,
                    max_width: eff_w,
                    max_height: eff_h,
                    image_format: eff_fmt,
                    quality: eff_q,
                    has_prev,
                    prev_hash,
                    masked_apps: mask_outcome.masked_apps,
                    privacy_redacted: mask_outcome.privacy_redacted,
                };
                compose_som_on_bgra(buf_ref, width, height, filtered_controls, &cfg)
            })
            .map_err(crate::error)?;

        {
            let mut g = self.lock_inner()?;
            g.has_prev = true;
            g.prev_hash = out.frame_hash;
            g.last_size = (out.width, out.height);
        }
        Ok(SomCaptureResult::from_output(py, out))
    }

    /// Capture a 1:1 native-resolution desktop region with optional SoM tags and coordinate remapping.
    #[pyo3(signature = (x, y, w, h, include_som = true, hwnd = None, controls = None, timeout_ms = 150, image_format = None, quality = None, exclude_apps = None))]
    #[allow(clippy::too_many_arguments)]
    fn zoom_region(
        &self,
        py: Python<'_>,
        x: i32,
        y: i32,
        w: i32,
        h: i32,
        include_som: bool,
        hwnd: Option<isize>,
        controls: Option<&Bound<'_, PyAny>>,
        timeout_ms: u64,
        image_format: Option<&str>,
        quality: Option<u8>,
        exclude_apps: Option<Vec<String>>,
    ) -> PyResult<ZoomRegionResult> {
        let (_, _, def_q) = *self
            .high_res_bounds
            .lock()
            .map_err(|_| pyo3::exceptions::PyRuntimeError::new_err("lock"))?;
        let parsed_controls = match controls {
            Some(obj) if !obj.is_none() => Some(controls_from_py(obj)?),
            _ => None,
        };
        let eff_fmt = image_format.unwrap_or(&self.default_format).to_string();
        let eff_q = quality.unwrap_or(def_q);
        zoom_region_impl(
            py,
            x,
            y,
            w,
            h,
            include_som,
            hwnd,
            parsed_controls,
            timeout_ms,
            eff_fmt,
            eff_q,
            exclude_apps,
        )
    }

    /// Crop a 1:1 native-pixel region from a supplied BGRA buffer with optional SoM overlay.
    #[pyo3(signature = (bgra, width, height, x, y, w, h, controls = None, include_som = true, image_format = None, quality = None, origin_x = 0, origin_y = 0))]
    #[allow(clippy::too_many_arguments)]
    fn zoom_region_bgra(
        &self,
        py: Python<'_>,
        bgra: &[u8],
        width: usize,
        height: usize,
        x: i32,
        y: i32,
        w: i32,
        h: i32,
        controls: Option<&Bound<'_, PyAny>>,
        include_som: bool,
        image_format: Option<&str>,
        quality: Option<u8>,
        origin_x: i32,
        origin_y: i32,
    ) -> PyResult<ZoomRegionResult> {
        let (_, _, def_q) = *self
            .high_res_bounds
            .lock()
            .map_err(|_| pyo3::exceptions::PyRuntimeError::new_err("lock"))?;
        let parsed_controls = match controls {
            Some(obj) if !obj.is_none() => controls_from_py(obj)?,
            _ => Vec::new(),
        };
        let eff_fmt = image_format.unwrap_or(&self.default_format);
        let eff_q = quality.unwrap_or(def_q);
        let out = py
            .detach(|| {
                compose_zoom_from_full_bgra(
                    bgra,
                    width,
                    height,
                    origin_x,
                    origin_y,
                    x,
                    y,
                    w,
                    h,
                    parsed_controls,
                    include_som,
                    eff_fmt,
                    eff_q,
                )
            })
            .map_err(crate::error)?;
        Ok(ZoomRegionResult::from_output(py, out))
    }

    fn reset(&self) -> PyResult<()> {
        let mut g = self.lock_inner()?;
        (g.has_prev, g.prev_hash) = (false, 0);
        Ok(())
    }

    fn close(&self) -> PyResult<()> {
        let mut g = self.lock_inner()?;
        g.has_prev = false;
        g.release_gdi();
        (g.rgb_buf, g.jpeg_buf) = (Vec::new(), Vec::new());
        Ok(())
    }

    #[getter]
    fn last_hash(&self) -> PyResult<u64> {
        Ok(self.lock_inner()?.prev_hash)
    }

    #[getter]
    fn last_size(&self) -> PyResult<(usize, usize)> {
        Ok(self.lock_inner()?.last_size)
    }
}

#[allow(clippy::too_many_arguments)]
fn zoom_region_impl(
    py: Python<'_>,
    x: i32,
    y: i32,
    w: i32,
    h: i32,
    include_som: bool,
    hwnd: Option<isize>,
    parsed_controls: Option<Vec<UiaControl>>,
    timeout_ms: u64,
    image_format: String,
    quality: u8,
    exclude_apps: Option<Vec<String>>,
) -> PyResult<ZoomRegionResult> {
    let eff_excludes = exclude_apps.unwrap_or_else(get_exclude_apps_rust);
    let eff_private = get_private_app_hwnd_rust();
    let out = py
        .detach(move || {
            let mut cap = capture_desktop_bgra_region(Some((x, y, w, h)))?;
            let windows = enumerate_visible_windows_win32();
            let mut mask_outcome = apply_privacy_masks_to_bgra(
                &mut cap.bgra,
                cap.width,
                cap.height,
                cap.origin_x,
                cap.origin_y,
                &windows,
                &eff_excludes,
                eff_private,
            );
            let ctrls = if include_som || parsed_controls.is_some() {
                extract_and_filter_controls(
                    hwnd,
                    timeout_ms,
                    DEFAULT_MAX_CONTROLS,
                    cap.origin_x,
                    cap.origin_y,
                    cap.width as u32,
                    cap.height as u32,
                    parsed_controls,
                    &windows,
                    &eff_excludes,
                    eff_private,
                    &mut mask_outcome,
                )?
            } else {
                Vec::new()
            };
            let mut res = compose_zoom_from_crop_bgra(
                &cap.bgra,
                cap.origin_x,
                cap.origin_y,
                cap.width,
                cap.height,
                cap.full_width,
                cap.full_height,
                ctrls,
                include_som,
                &image_format,
                quality,
            )?;
            res.masked_apps = mask_outcome.masked_apps;
            res.privacy_redacted = mask_outcome.privacy_redacted;
            Ok::<ZoomComposeOutput, String>(res)
        })
        .map_err(crate::error)?;
    Ok(ZoomRegionResult::from_output(py, out))
}

#[pyfunction]
#[pyo3(
    name = "capture_with_som",
    signature = (controls = None, hwnd = None, timeout_ms = DEFAULT_UIA_TIMEOUT_MS, max_controls = DEFAULT_MAX_CONTROLS, image_format = "png", quality = 90, max_width = DEFAULT_HIGH_RES_W, max_height = DEFAULT_HIGH_RES_H, exclude_apps = None, private_app_hwnd = None)
)]
#[allow(clippy::too_many_arguments)]
fn capture_with_som_py(
    py: Python<'_>,
    controls: Option<&Bound<'_, PyAny>>,
    hwnd: Option<isize>,
    timeout_ms: u64,
    max_controls: usize,
    image_format: &str,
    quality: u8,
    max_width: usize,
    max_height: usize,
    exclude_apps: Option<Vec<String>>,
    private_app_hwnd: Option<isize>,
) -> PyResult<SomCaptureResult> {
    let parsed_controls = match controls {
        Some(obj) if !obj.is_none() => Some(controls_from_py(obj)?),
        _ => None,
    };
    let eff_fmt = image_format.to_string();
    let eff_excludes = exclude_apps.unwrap_or_else(get_exclude_apps_rust);
    let eff_private = private_app_hwnd
        .filter(|&h| h > 0)
        .or_else(get_private_app_hwnd_rust);
    let out = py
        .detach(move || {
            let mut cap = capture_desktop_bgra_region(None)?;
            let windows = enumerate_visible_windows_win32();
            let mut mask_outcome = apply_privacy_masks_to_bgra(
                &mut cap.bgra,
                cap.width,
                cap.height,
                cap.origin_x,
                cap.origin_y,
                &windows,
                &eff_excludes,
                eff_private,
            );
            let ctrls = extract_and_filter_controls(
                hwnd,
                timeout_ms,
                max_controls.clamp(1, 500),
                cap.origin_x,
                cap.origin_y,
                cap.width as u32,
                cap.height as u32,
                parsed_controls,
                &windows,
                &eff_excludes,
                eff_private,
                &mut mask_outcome,
            )?;
            let cfg = SomComposeConfig {
                origin_x: cap.origin_x,
                origin_y: cap.origin_y,
                max_width,
                max_height,
                image_format: eff_fmt,
                quality,
                has_prev: false,
                prev_hash: 0,
                masked_apps: mask_outcome.masked_apps,
                privacy_redacted: mask_outcome.privacy_redacted,
            };
            compose_som_on_bgra(&cap.bgra, cap.width, cap.height, ctrls, &cfg)
        })
        .map_err(crate::error)?;
    Ok(SomCaptureResult::from_output(py, out))
}

#[pyfunction]
#[pyo3(
    name = "process_bgra_with_som",
    signature = (bgra, width, height, controls, image_format = "png", quality = 90, max_width = DEFAULT_HIGH_RES_W, max_height = DEFAULT_HIGH_RES_H, origin_x = 0, origin_y = 0, exclude_apps = None, private_app_hwnd = None, privacy_windows = None)
)]
#[allow(clippy::too_many_arguments)]
fn process_bgra_with_som_py(
    py: Python<'_>,
    bgra: &[u8],
    width: usize,
    height: usize,
    controls: &Bound<'_, PyAny>,
    image_format: &str,
    quality: u8,
    max_width: usize,
    max_height: usize,
    origin_x: i32,
    origin_y: i32,
    exclude_apps: Option<Vec<String>>,
    private_app_hwnd: Option<isize>,
    privacy_windows: Option<&Bound<'_, PyAny>>,
) -> PyResult<SomCaptureResult> {
    let parsed_controls = controls_from_py(controls)?;
    let parsed_windows = match privacy_windows {
        Some(obj) if !obj.is_none() => Some(parse_privacy_windows_py(obj)?),
        _ => None,
    };
    let eff_excludes = exclude_apps.unwrap_or_else(get_exclude_apps_rust);
    let eff_private = private_app_hwnd
        .filter(|&h| h > 0)
        .or_else(get_private_app_hwnd_rust);
    let out = py
        .detach(|| {
            let mut masked_bgra;
            let (buf_ref, mut mask_outcome, wins): (&[u8], PrivacyMaskOutcome, Vec<PrivacyWindow>) =
                if parsed_windows.is_some() || eff_private.is_some() {
                    masked_bgra = bgra.to_vec();
                    let wins = parsed_windows.unwrap_or_default();
                    let outcome = apply_privacy_masks_to_bgra(
                        &mut masked_bgra,
                        width,
                        height,
                        origin_x,
                        origin_y,
                        &wins,
                        &eff_excludes,
                        eff_private,
                    );
                    (&masked_bgra, outcome, wins)
                } else {
                    (bgra, PrivacyMaskOutcome::default(), Vec::new())
                };
            let filtered_controls = filter_controls_with_privacy(
                parsed_controls,
                &mut mask_outcome,
                &wins,
                &eff_excludes,
                eff_private,
            );
            let cfg = SomComposeConfig {
                origin_x,
                origin_y,
                max_width,
                max_height,
                image_format: image_format.to_string(),
                quality,
                has_prev: false,
                prev_hash: 0,
                masked_apps: mask_outcome.masked_apps,
                privacy_redacted: mask_outcome.privacy_redacted,
            };
            compose_som_on_bgra(buf_ref, width, height, filtered_controls, &cfg)
        })
        .map_err(crate::error)?;
    Ok(SomCaptureResult::from_output(py, out))
}

#[pyfunction]
#[pyo3(
    name = "zoom_region",
    signature = (x, y, w, h, include_som = true, hwnd = None, controls = None, timeout_ms = DEFAULT_UIA_TIMEOUT_MS, image_format = "png", quality = 90, exclude_apps = None)
)]
#[allow(clippy::too_many_arguments)]
fn zoom_region_py(
    py: Python<'_>,
    x: i32,
    y: i32,
    w: i32,
    h: i32,
    include_som: bool,
    hwnd: Option<isize>,
    controls: Option<&Bound<'_, PyAny>>,
    timeout_ms: u64,
    image_format: &str,
    quality: u8,
    exclude_apps: Option<Vec<String>>,
) -> PyResult<ZoomRegionResult> {
    let parsed_controls = match controls {
        Some(obj) if !obj.is_none() => Some(controls_from_py(obj)?),
        _ => None,
    };
    zoom_region_impl(
        py,
        x,
        y,
        w,
        h,
        include_som,
        hwnd,
        parsed_controls,
        timeout_ms,
        image_format.to_string(),
        quality,
        exclude_apps,
    )
}

#[pyfunction]
#[pyo3(
    name = "zoom_region_bgra",
    signature = (bgra, width, height, x, y, w, h, controls = None, include_som = true, image_format = "png", quality = 90, origin_x = 0, origin_y = 0)
)]
#[allow(clippy::too_many_arguments)]
fn zoom_region_bgra_py(
    py: Python<'_>,
    bgra: &[u8],
    width: usize,
    height: usize,
    x: i32,
    y: i32,
    w: i32,
    h: i32,
    controls: Option<&Bound<'_, PyAny>>,
    include_som: bool,
    image_format: &str,
    quality: u8,
    origin_x: i32,
    origin_y: i32,
) -> PyResult<ZoomRegionResult> {
    let parsed_controls = match controls {
        Some(obj) if !obj.is_none() => controls_from_py(obj)?,
        _ => Vec::new(),
    };
    let out = py
        .detach(|| {
            compose_zoom_from_full_bgra(
                bgra,
                width,
                height,
                origin_x,
                origin_y,
                x,
                y,
                w,
                h,
                parsed_controls,
                include_som,
                image_format,
                quality,
            )
        })
        .map_err(crate::error)?;
    Ok(ZoomRegionResult::from_output(py, out))
}

#[pyfunction]
#[pyo3(name = "compute_xxhash64", signature = (data, seed = 0))]
fn compute_xxhash64_py(py: Python<'_>, data: &[u8], seed: u64) -> u64 {
    py.detach(|| compute_xxh64(data, seed))
}

#[pyfunction]
#[pyo3(name = "compute_frame_diff_pct", signature = (bgra_a, bgra_b))]
fn compute_frame_diff_pct_py(py: Python<'_>, bgra_a: &[u8], bgra_b: &[u8]) -> PyResult<f32> {
    py.detach(|| frame_diff_pct_bgra(bgra_a, bgra_b))
        .map_err(crate::error)
}

#[pyfunction]
#[pyo3(name = "set_exclude_apps", signature = (apps))]
fn set_exclude_apps_py(apps: Vec<String>) {
    set_exclude_apps_rust(apps);
}

#[pyfunction]
#[pyo3(name = "get_exclude_apps")]
fn get_exclude_apps_py() -> Vec<String> {
    get_exclude_apps_rust()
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

pub fn register_submodule(parent: &Bound<'_, PyModule>) -> PyResult<()> {
    let sub = PyModule::new(parent.py(), "screen_streamer")?;
    sub.add_class::<NativeScreenStreamer>()?;
    sub.add_class::<SomCaptureResult>()?;
    sub.add_class::<ZoomRegionResult>()?;
    sub.add_function(wrap_pyfunction!(capture_with_som_py, &sub)?)?;
    sub.add_function(wrap_pyfunction!(process_bgra_with_som_py, &sub)?)?;
    sub.add_function(wrap_pyfunction!(zoom_region_py, &sub)?)?;
    sub.add_function(wrap_pyfunction!(zoom_region_bgra_py, &sub)?)?;
    sub.add_function(wrap_pyfunction!(compute_xxhash64_py, &sub)?)?;
    sub.add_function(wrap_pyfunction!(compute_frame_diff_pct_py, &sub)?)?;
    sub.add_function(wrap_pyfunction!(set_exclude_apps_py, &sub)?)?;
    sub.add_function(wrap_pyfunction!(get_exclude_apps_py, &sub)?)?;
    sub.add_function(wrap_pyfunction!(set_private_app_hwnd_py, &sub)?)?;
    sub.add_function(wrap_pyfunction!(get_private_app_hwnd_py, &sub)?)?;
    for name in [
        "compute_tile_block_hash_bgra",
        "downscale_bgra_to_rgb_bytes",
    ] {
        sub.setattr(name, parent.getattr(name)?)?;
    }
    parent.add_submodule(&sub)?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    fn make_bgra(w: usize, h: usize, sx: usize) -> Vec<u8> {
        let mut buf = vec![20u8; w * h * 4];
        for y in 0..h {
            buf[y * w * 4 + sx * 4..y * w * 4 + (sx + 40) * 4].fill(255);
        }
        buf
    }

    #[test]
    fn streamer_skips_identical_frames_and_bounds_jpeg() {
        let mut inner = StreamerInner::new(960, 540, 72, 60 * 1024);
        let (a, b) = (make_bgra(1366, 768, 80), make_bgra(1366, 768, 600));
        assert!(inner.process_bgra(&a, 1366, 768).unwrap());
        assert!(
            !inner.jpeg_buf.is_empty()
                && inner.jpeg_buf.len() <= 60 * 1024
                && &inner.jpeg_buf[..2] == b"\xff\xd8"
        );
        assert!(!inner.process_bgra(&a, 1366, 768).unwrap());
        assert!(inner.process_bgra(&b, 1366, 768).unwrap() && inner.jpeg_buf.len() <= 60 * 1024);
    }

    #[test]
    fn fit_dimensions_preserves_aspect_within_960x540() {
        for (sw, sh, ew, eh) in [
            (1920, 1080, 960, 540),
            (1366, 768, 960, 540),
            (800, 600, 720, 540),
            (640, 360, 640, 360),
        ] {
            assert_eq!(fit_dimensions(sw, sh, 960, 540), (ew, eh));
        }
    }

    #[test]
    fn exclusion_mask_respects_z_order_and_private_mode_masks_outside() {
        let w = 120usize;
        let h = 100usize;
        let mut bgra = vec![0u8; w * h * 4];
        for y in 0..h {
            for x in 0..w {
                let idx = (y * w + x) * 4;
                if (60..100).contains(&x) && (30..70).contains(&y) {
                    bgra[idx..idx + 4].copy_from_slice(&[255, 0, 0, 255]); // Notepad foreground
                } else if (10..80).contains(&x) && (10..80).contains(&y) {
                    bgra[idx..idx + 4].copy_from_slice(&[0, 0, 255, 255]); // KeePass occluded
                } else {
                    bgra[idx..idx + 4].copy_from_slice(&[0, 255, 0, 255]);
                }
            }
        }
        let wins = vec![
            PrivacyWindow {
                hwnd: 1,
                process_name: "notepad.exe".to_string(),
                title: "Notes".to_string(),
                rect: (60, 30, 100, 70),
                is_opaque_occluder: true,
            },
            PrivacyWindow {
                hwnd: 2,
                process_name: "KeePass.exe".to_string(),
                title: "Vault".to_string(),
                rect: (10, 10, 80, 80),
                is_opaque_occluder: true,
            },
        ];
        let out = apply_privacy_masks_to_bgra(
            &mut bgra,
            w,
            h,
            0,
            0,
            &wins,
            &["KeePass.exe".to_string()],
            None,
        );
        assert!(out.privacy_redacted);
        assert_eq!(out.masked_apps, vec!["KeePass.exe".to_string()]);
        // Unoccluded KeePass pixel (20, 20) is masked
        let kp_idx = (20 * w + 20) * 4;
        assert_ne!(bgra[kp_idx + 2], 255);
        // Occluded by Notepad (70, 50) remains blue
        let np_idx = (50 * w + 70) * 4;
        assert_eq!(&bgra[np_idx..np_idx + 4], &[255, 0, 0, 255]);

        // Single-App Private Mode locks to Notepad (hwnd 1)
        let mut priv_bgra = vec![255u8; w * h * 4];
        let priv_out = apply_privacy_masks_to_bgra(
            &mut priv_bgra,
            w,
            h,
            0,
            0,
            &wins,
            &[],
            Some(1),
        );
        assert!(priv_out.privacy_redacted);
        assert_eq!(&priv_bgra[(50 * w + 70) * 4..(50 * w + 70) * 4 + 4], &[255, 255, 255, 255]);
        assert_eq!(&priv_bgra[(5 * w + 5) * 4..(5 * w + 5) * 4 + 4], &MASK_MATTE_BGRA);
    }

    #[test]
    fn transparent_overlay_never_occludes_excluded_app_and_filters_controls() {
        // Wispr Flow-like WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW
        assert!(!is_window_opaque_occluder(0x0808_00A8, false));
        assert!(!is_window_opaque_occluder(0x0000_0020, true)); // WS_EX_TRANSPARENT
        assert!(!is_window_opaque_occluder(0x0008_0000, false)); // WS_EX_LAYERED non-opaque
        assert!(!is_window_opaque_occluder(0x0800_0000, true)); // WS_EX_NOACTIVATE
        assert!(is_window_opaque_occluder(0x0000_0100, true)); // Normal app window
        assert!(is_window_opaque_occluder(0x0008_0000, true)); // WS_EX_LAYERED with alpha=255

        let w = 120usize;
        let h = 100usize;
        let mut bgra = vec![0u8; w * h * 4];
        for y in 0..h {
            for x in 0..w {
                let idx = (y * w + x) * 4;
                if (10..110).contains(&x) && (10..90).contains(&y) {
                    bgra[idx..idx + 4].copy_from_slice(&[0, 0, 255, 255]); // Excluded Chrome
                } else {
                    bgra[idx..idx + 4].copy_from_slice(&[0, 255, 0, 255]);
                }
            }
        }
        let wins = vec![
            PrivacyWindow {
                hwnd: 101,
                process_name: "Wispr Flow.exe".to_string(),
                title: "Status".to_string(),
                rect: (40, 10, 110, 90),
                is_opaque_occluder: false,
            },
            PrivacyWindow {
                hwnd: 102,
                process_name: "chrome.exe".to_string(),
                title: "Bank - Google Chrome".to_string(),
                rect: (10, 10, 110, 90),
                is_opaque_occluder: true,
            },
        ];
        let mut out = apply_privacy_masks_to_bgra(
            &mut bgra,
            w,
            h,
            0,
            0,
            &wins,
            &["chrome.exe".to_string()],
            None,
        );
        assert!(out.privacy_redacted);
        // Pixel underneath transparent Wispr Flow overlay (x=80, y=50) stays 100% masked!
        assert_eq!(&bgra[(50 * w + 80) * 4..(50 * w + 80) * 4 + 4], &MASK_MATTE_BGRA);

        let ctrls = vec![
            UiaControl {
                id: 1,
                hwnd: 102,
                runtime_id: vec![1, 2],
                name: "Omnibox".to_string(),
                control_type: "Edit".to_string(),
                automation_id: String::new(),
                class_name: String::new(),
                value: Some("secret".to_string()),
                bbox_screen: (20, 20, 100, 40),
                bbox_normalized: (0.1, 0.2, 0.8, 0.4),
                is_enabled: true,
                is_offscreen: false,
                is_password: false,
                supported_patterns: vec!["Value".to_string()],
                has_keyboard_focus: false,
            },
            UiaControl {
                id: 2,
                hwnd: 103,
                runtime_id: vec![3, 4],
                name: "Desktop Icon".to_string(),
                control_type: "Button".to_string(),
                automation_id: String::new(),
                class_name: String::new(),
                value: None,
                bbox_screen: (0, 0, 8, 8),
                bbox_normalized: (0.0, 0.0, 0.06, 0.08),
                is_enabled: true,
                is_offscreen: false,
                is_password: false,
                supported_patterns: vec!["Invoke".to_string()],
                has_keyboard_focus: false,
            },
        ];
        let kept = filter_controls_with_privacy(
            ctrls,
            &mut out,
            &wins,
            &["chrome.exe".to_string()],
            None,
        );
        assert_eq!(kept.len(), 1);
        assert_eq!(kept[0].name, "Desktop Icon");
    }
}
