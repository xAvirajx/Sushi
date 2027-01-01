//! Native Win32 Click-Through Guide, Dry-Run & Drive Overlay HUD (`UpdateLayeredWindow`).
//!
//! Window flags: `WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOPMOST | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW`.
//! Strictly click-through via `WM_NCHITTEST -> HTTRANSPARENT (-1)`, `WDA_EXCLUDEFROMCAPTURE`,
//! zero focus stealing, and `0 Hz` idle redraws.

use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex, mpsc};
use std::thread::{self, JoinHandle};

use pyo3::prelude::*;

pub const WS_EX_LAYERED: u32 = 0x0008_0000;
pub const WS_EX_TRANSPARENT: u32 = 0x0000_0020;
pub const WS_EX_TOPMOST: u32 = 0x0000_0008;
pub const WS_EX_TOOLWINDOW: u32 = 0x0000_0080;
pub const WS_EX_NOACTIVATE: u32 = 0x0800_0000;
pub const HUD_EX_STYLE: u32 =
    WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOPMOST | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW;
pub const HTTRANSPARENT: isize = -1;
pub const WDA_EXCLUDEFROMCAPTURE: u32 = 0x0000_0011;

// Default Liquid Glass palette (Deep Oceanic Teal, premultiplied-ready RGBA)
const COL_HALO_DARK: [u8; 4] = [8, 22, 26, 176];
const COL_STEEL_SLATE: [u8; 4] = [96, 165, 250, 255];
const COL_SIGNAL_VERMILION: [u8; 4] = [248, 113, 113, 255];

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct HudTheme {
    pub accent_key: &'static str,
    pub appearance_key: &'static str,
    pub pill_bg: [u8; 4],
    pub pill_rim: [u8; 4],
    pub accent: [u8; 4],
    pub accent_bright: [u8; 4],
    pub halo: [u8; 4],
    pub ink: [u8; 4],
    pub danger: [u8; 4],
    pub step_ink: [u8; 4],
}

impl Default for HudTheme {
    fn default() -> Self {
        Self::from_names("teal", "dark")
    }
}

impl HudTheme {
    pub fn from_names(accent: &str, appearance: &str) -> Self {
        let acc = match accent.trim().to_ascii_lowercase().as_str() {
            "rust" | "copper" | "terracotta" | "amber" => "rust",
            "obsidian" | "monochrome" | "silver" => "obsidian",
            "cobalt" | "sapphire" | "blue" => "cobalt",
            "sage" | "moss" | "eucalyptus" | "green" => "sage",
            "cyber" | "cyberpunk" | "neon" | "synthwave" | "magenta" => "cyber",
            _ => "teal",
        };
        let is_light = matches!(
            appearance.trim().to_ascii_lowercase().as_str(),
            "light" | "light frost" | "light-frost" | "day"
        );
        match (acc, is_light) {
            ("teal", false) => Self {
                accent_key: "teal",
                appearance_key: "dark",
                pill_bg: [10, 26, 30, 198],
                pill_rim: [153, 246, 228, 168],
                accent: [20, 184, 166, 255],
                accent_bright: [45, 212, 191, 255],
                halo: COL_HALO_DARK,
                ink: [240, 253, 250, 255],
                danger: COL_SIGNAL_VERMILION,
                step_ink: [8, 22, 26, 255],
            },
            ("teal", true) => Self {
                accent_key: "teal",
                appearance_key: "light",
                pill_bg: [242, 251, 250, 228],
                pill_rim: [255, 255, 255, 238],
                accent: [13, 148, 136, 255],
                accent_bright: [13, 148, 136, 255],
                halo: [10, 34, 38, 92],
                ink: [10, 34, 38, 255],
                danger: [220, 38, 38, 255],
                step_ink: [255, 255, 255, 255],
            },
            ("rust", false) => Self {
                accent_key: "rust",
                appearance_key: "dark",
                pill_bg: [28, 16, 12, 204],
                pill_rim: [253, 186, 116, 176],
                accent: [234, 88, 12, 255],
                accent_bright: [251, 146, 60, 255],
                halo: [24, 13, 9, 184],
                ink: [255, 247, 237, 255],
                danger: COL_SIGNAL_VERMILION,
                step_ink: [28, 14, 10, 255],
            },
            ("rust", true) => Self {
                accent_key: "rust",
                appearance_key: "light",
                pill_bg: [255, 247, 241, 228],
                pill_rim: [255, 255, 255, 240],
                accent: [194, 65, 12, 255],
                accent_bright: [194, 65, 12, 255],
                halo: [38, 18, 11, 92],
                ink: [38, 18, 11, 255],
                danger: [220, 38, 38, 255],
                step_ink: [255, 255, 255, 255],
            },
            ("obsidian", false) => Self {
                accent_key: "obsidian",
                appearance_key: "dark",
                pill_bg: [15, 17, 21, 208],
                pill_rim: [226, 232, 240, 168],
                accent: [203, 213, 225, 255],
                accent_bright: [226, 232, 240, 255],
                halo: [10, 12, 16, 184],
                ink: [248, 250, 252, 255],
                danger: COL_SIGNAL_VERMILION,
                step_ink: [15, 17, 21, 255],
            },
            ("obsidian", true) => Self {
                accent_key: "obsidian",
                appearance_key: "light",
                pill_bg: [248, 250, 252, 232],
                pill_rim: [255, 255, 255, 242],
                accent: [51, 65, 85, 255],
                accent_bright: [51, 65, 85, 255],
                halo: [15, 23, 42, 92],
                ink: [15, 23, 42, 255],
                danger: [220, 38, 38, 255],
                step_ink: [255, 255, 255, 255],
            },
            ("cobalt", false) => Self {
                accent_key: "cobalt",
                appearance_key: "dark",
                pill_bg: [11, 20, 38, 204],
                pill_rim: [147, 197, 253, 176],
                accent: [59, 130, 246, 255],
                accent_bright: Col_COBALT_BRIGHT(),
                halo: [8, 15, 30, 184],
                ink: [239, 246, 255, 255],
                danger: COL_SIGNAL_VERMILION,
                step_ink: [11, 20, 38, 255],
            },
            ("cobalt", true) => Self {
                accent_key: "cobalt",
                appearance_key: "light",
                pill_bg: [241, 246, 255, 228],
                pill_rim: [255, 255, 255, 240],
                accent: [29, 78, 216, 255],
                accent_bright: [29, 78, 216, 255],
                halo: [15, 28, 62, 92],
                ink: [15, 28, 62, 255],
                danger: [220, 38, 38, 255],
                step_ink: [255, 255, 255, 255],
            },
            ("sage", false) => Self {
                accent_key: "sage",
                appearance_key: "dark",
                pill_bg: [12, 26, 20, 200],
                pill_rim: [167, 243, 208, 168],
                accent: [16, 185, 129, 255],
                accent_bright: [52, 211, 153, 255],
                halo: [8, 20, 15, 184],
                ink: [236, 253, 245, 255],
                danger: COL_SIGNAL_VERMILION,
                step_ink: [12, 26, 20, 255],
            },
            ("sage", true) => Self {
                accent_key: "sage",
                appearance_key: "light",
                pill_bg: [242, 252, 247, 228],
                pill_rim: [255, 255, 255, 240],
                accent: [5, 150, 105, 255],
                accent_bright: [5, 150, 105, 255],
                halo: [12, 40, 29, 92],
                ink: [12, 40, 29, 255],
                danger: [220, 38, 38, 255],
                step_ink: [255, 255, 255, 255],
            },
            ("cyber", false) => Self {
                accent_key: "cyber",
                appearance_key: "dark",
                pill_bg: [10, 12, 28, 208],
                pill_rim: [255, 43, 214, 176],
                accent: [0, 240, 255, 255],
                accent_bright: [255, 43, 214, 255],
                halo: [8, 10, 24, 188],
                ink: [236, 254, 255, 255],
                danger: [255, 77, 109, 255],
                step_ink: [10, 12, 28, 255],
            },
            ("cyber", true) => Self {
                accent_key: "cyber",
                appearance_key: "light",
                pill_bg: [244, 248, 255, 232],
                pill_rim: [255, 255, 255, 242],
                accent: [192, 38, 211, 255],
                accent_bright: [8, 145, 178, 255],
                halo: [17, 15, 44, 92],
                ink: [17, 15, 44, 255],
                danger: [220, 38, 38, 255],
                step_ink: [255, 255, 255, 255],
            },
            _ => unreachable!(),
        }
    }
}

#[allow(non_snake_case)]
const fn Col_COBALT_BRIGHT() -> [u8; 4] {
    COL_STEEL_SLATE
}

#[derive(Clone, Debug)]
pub struct GuideStepSpec {
    pub bbox: (i32, i32, i32, i32),
    pub arrow_from: (i32, i32),
    pub arrow_to: (i32, i32),
    pub step_number: u32,
    pub label: String,
}

#[derive(Clone, Debug)]
pub struct DryRunSpec {
    pub bbox: (i32, i32, i32, i32),
    pub target_coords: (i32, i32),
    pub caption: String,
    pub is_red: bool,
}

#[derive(Clone, Debug)]
pub struct VirtualPointerSpec {
    pub x: i32,
    pub y: i32,
    pub label: String,
}

#[derive(Clone, Debug)]
enum HudScene {
    Empty,
    Guide(Vec<GuideStepSpec>),
    DryRun(DryRunSpec),
    Drive(String),
    VirtualPointer(VirtualPointerSpec),
}

/// Clamp a callout rectangle `(x, y, w, h)` strictly inside monitor bounds `[mon_x..mon_x+mon_w, mon_y..mon_y+mon_h)`.
pub fn clamp_label_rect(
    x: i32,
    y: i32,
    w: i32,
    h: i32,
    mon_x: i32,
    mon_y: i32,
    mon_w: i32,
    mon_h: i32,
    margin: i32,
) -> (i32, i32, i32, i32) {
    let eff_mw = mon_w.max(1);
    let eff_mh = mon_h.max(1);
    let m = margin.max(0).min((eff_mw / 4).min(eff_mh / 4));
    let cw = w.max(1).min((eff_mw - 2 * m).max(1));
    let ch = h.max(1).min((eff_mh - 2 * m).max(1));
    let min_x = mon_x + m;
    let max_x = (mon_x + eff_mw - m - cw).max(min_x);
    let min_y = mon_y + m;
    let max_y = (mon_y + eff_mh - m - ch).max(min_y);
    let cx = x.clamp(min_x, max_x);
    let cy = y.clamp(min_y, max_y);
    (cx, cy, cx + cw, cy + ch)
}

#[inline]
fn blend_premul(buf: &mut [u8], w: usize, h: usize, x: i32, y: i32, rgba: [u8; 4], cov: f32) {
    if x < 0 || y < 0 || x >= w as i32 || y >= h as i32 || cov <= 0.001 {
        return;
    }
    let sa = ((rgba[3] as f32) * cov.clamp(0.0, 1.0)).round() as u16;
    if sa == 0 {
        return;
    }
    let idx = (y as usize * w + x as usize) * 4;
    let sr = ((rgba[0] as u16) * sa + 127) / 255;
    let sg = ((rgba[1] as u16) * sa + 127) / 255;
    let sb = ((rgba[2] as u16) * sa + 127) / 255;
    let inv = 255 - sa;
    buf[idx] = (sb + ((buf[idx] as u16) * inv + 127) / 255).min(255) as u8;
    buf[idx + 1] = (sg + ((buf[idx + 1] as u16) * inv + 127) / 255).min(255) as u8;
    buf[idx + 2] = (sr + ((buf[idx + 2] as u16) * inv + 127) / 255).min(255) as u8;
    buf[idx + 3] = (sa + ((buf[idx + 3] as u16) * inv + 127) / 255).min(255) as u8;
}

fn sdf_rounded_box(px: f32, py: f32, cx: f32, cy: f32, hx: f32, hy: f32, r: f32) -> f32 {
    let qx = (px - cx).abs() - (hx - r).max(0.0);
    let qy = (py - cy).abs() - (hy - r).max(0.0);
    let out = qx.max(0.0).hypot(qy.max(0.0));
    let inn = qx.max(qy).min(0.0);
    out + inn - r
}

#[allow(clippy::too_many_arguments)]
fn draw_rounded_rect_fill(
    buf: &mut [u8],
    w: usize,
    h: usize,
    left: i32,
    top: i32,
    right: i32,
    bottom: i32,
    radius: f32,
    rgba: [u8; 4],
) {
    let x0 = (left - 2).max(0);
    let y0 = (top - 2).max(0);
    let x1 = (right + 2).min(w as i32);
    let y1 = (bottom + 2).min(h as i32);
    if x1 <= x0 || y1 <= y0 {
        return;
    }
    let cx = (left + right) as f32 * 0.5;
    let cy = (top + bottom) as f32 * 0.5;
    let hx = ((right - left) as f32 * 0.5).max(1.0);
    let hy = ((bottom - top) as f32 * 0.5).max(1.0);
    let r = radius.clamp(0.0, hx.min(hy));
    for y in y0..y1 {
        for x in x0..x1 {
            let d = sdf_rounded_box(x as f32 + 0.5, y as f32 + 0.5, cx, cy, hx, hy, r);
            let cov = (0.5 - d).clamp(0.0, 1.0);
            if cov > 0.001 {
                blend_premul(buf, w, h, x, y, rgba, cov);
            }
        }
    }
}

#[allow(clippy::too_many_arguments)]
fn draw_rounded_rect_stroke(
    buf: &mut [u8],
    w: usize,
    h: usize,
    left: i32,
    top: i32,
    right: i32,
    bottom: i32,
    radius: f32,
    thickness: f32,
    rgba: [u8; 4],
) {
    let pad = thickness.ceil() as i32 + 2;
    let x0 = (left - pad).max(0);
    let y0 = (top - pad).max(0);
    let x1 = (right + pad).min(w as i32);
    let y1 = (bottom + pad).min(h as i32);
    if x1 <= x0 || y1 <= y0 {
        return;
    }
    let cx = (left + right) as f32 * 0.5;
    let cy = (top + bottom) as f32 * 0.5;
    let hx = ((right - left) as f32 * 0.5).max(1.0);
    let hy = ((bottom - top) as f32 * 0.5).max(1.0);
    let r = radius.clamp(0.0, hx.min(hy));
    let half_t = (thickness * 0.5).max(0.5);
    for y in y0..y1 {
        for x in x0..x1 {
            let d = sdf_rounded_box(x as f32 + 0.5, y as f32 + 0.5, cx, cy, hx, hy, r).abs()
                - half_t;
            let cov = (0.5 - d).clamp(0.0, 1.0);
            if cov > 0.001 {
                blend_premul(buf, w, h, x, y, rgba, cov);
            }
        }
    }
}

fn draw_filled_circle(
    buf: &mut [u8],
    w: usize,
    h: usize,
    cx: f32,
    cy: f32,
    radius: f32,
    rgba: [u8; 4],
) {
    let x0 = (cx - radius - 2.0).floor() as i32;
    let y0 = (cy - radius - 2.0).floor() as i32;
    let x1 = (cx + radius + 2.0).ceil() as i32;
    let y1 = (cy + radius + 2.0).ceil() as i32;
    for y in y0.max(0)..y1.min(h as i32) {
        for x in x0.max(0)..x1.min(w as i32) {
            let d = (x as f32 + 0.5 - cx).hypot(y as f32 + 0.5 - cy) - radius;
            let cov = (0.5 - d).clamp(0.0, 1.0);
            if cov > 0.001 {
                blend_premul(buf, w, h, x, y, rgba, cov);
            }
        }
    }
}

#[allow(clippy::too_many_arguments)]
fn draw_thick_line(
    buf: &mut [u8],
    w: usize,
    h: usize,
    x0: f32,
    y0: f32,
    x1: f32,
    y1: f32,
    thickness: f32,
    rgba: [u8; 4],
) {
    let pad = thickness.ceil() as i32 + 2;
    let min_x = (x0.min(x1).floor() as i32 - pad).max(0);
    let min_y = (y0.min(y1).floor() as i32 - pad).max(0);
    let max_x = (x0.max(x1).ceil() as i32 + pad).min(w as i32);
    let max_y = (y0.max(y1).ceil() as i32 + pad).min(h as i32);
    let vx = x1 - x0;
    let vy = y1 - y0;
    let len_sq = vx * vx + vy * vy;
    let half_t = (thickness * 0.5).max(0.5);
    for y in min_y..max_y {
        for x in min_x..max_x {
            let px = x as f32 + 0.5;
            let py = y as f32 + 0.5;
            let d = if len_sq <= 1e-6 {
                (px - x0).hypot(py - y0)
            } else {
                let t = (((px - x0) * vx + (py - y0) * vy) / len_sq).clamp(0.0, 1.0);
                (px - (x0 + t * vx)).hypot(py - (y0 + t * vy))
            } - half_t;
            let cov = (0.5 - d).clamp(0.0, 1.0);
            if cov > 0.001 {
                blend_premul(buf, w, h, x, y, rgba, cov);
            }
        }
    }
}

fn draw_filled_triangle(
    buf: &mut [u8],
    w: usize,
    h: usize,
    p0: (f32, f32),
    p1: (f32, f32),
    p2: (f32, f32),
    rgba: [u8; 4],
) {
    let min_x = (p0.0.min(p1.0).min(p2.0).floor() as i32 - 1).max(0);
    let min_y = (p0.1.min(p1.1).min(p2.1).floor() as i32 - 1).max(0);
    let max_x = (p0.0.max(p1.0).max(p2.0).ceil() as i32 + 1).min(w as i32);
    let max_y = (p0.1.max(p1.1).max(p2.1).ceil() as i32 + 1).min(h as i32);
    let area = (p1.0 - p0.0) * (p2.1 - p0.1) - (p1.1 - p0.1) * (p2.0 - p0.0);
    if area.abs() < 1e-4 {
        return;
    }
    let sign = if area >= 0.0 { 1.0 } else { -1.0 };
    let edge = |a: (f32, f32), b: (f32, f32), p: (f32, f32)| -> f32 {
        ((p.0 - a.0) * (b.1 - a.1) - (p.1 - a.1) * (b.0 - a.0)) * sign
    };
    for y in min_y..max_y {
        for x in min_x..max_x {
            let p = (x as f32 + 0.5, y as f32 + 0.5);
            if edge(p0, p1, p) <= 0.5 && edge(p1, p2, p) <= 0.5 && edge(p2, p0, p) <= 0.5 {
                blend_premul(buf, w, h, x, y, rgba, 1.0);
            }
        }
    }
}

fn draw_arrow(
    buf: &mut [u8],
    w: usize,
    h: usize,
    from: (i32, i32),
    to: (i32, i32),
    dpi_scale: f32,
    rgba: [u8; 4],
) {
    let dx = (to.0 - from.0) as f32;
    let dy = (to.1 - from.1) as f32;
    let dist = dx.hypot(dy);
    if dist < 2.0 {
        return;
    }
    let ux = dx / dist;
    let uy = dy / dist;
    let head_len = (13.0 * dpi_scale).clamp(10.0, 22.0);
    let head_w = (7.0 * dpi_scale).clamp(5.0, 12.0);
    let shaft_end = (to.0 as f32 - ux * (head_len * 0.7), to.1 as f32 - uy * (head_len * 0.7));
    draw_thick_line(
        buf,
        w,
        h,
        from.0 as f32,
        from.1 as f32,
        shaft_end.0,
        shaft_end.1,
        (4.5 * dpi_scale).max(3.5),
        COL_HALO_DARK,
    );
    draw_thick_line(
        buf,
        w,
        h,
        from.0 as f32,
        from.1 as f32,
        shaft_end.0,
        shaft_end.1,
        (2.5 * dpi_scale).max(2.0),
        rgba,
    );
    let tip = (to.0 as f32, to.1 as f32);
    let base_cx = tip.0 - ux * head_len;
    let base_cy = tip.1 - uy * head_len;
    let px = -uy;
    let py = ux;
    draw_filled_triangle(
        buf,
        w,
        h,
        tip,
        (base_cx + px * head_w, base_cy + py * head_w),
        (base_cx - px * head_w, base_cy - py * head_w),
        rgba,
    );
}

#[allow(clippy::too_many_arguments)]
fn draw_dashed_rect(
    buf: &mut [u8],
    w: usize,
    h: usize,
    left: i32,
    top: i32,
    right: i32,
    bottom: i32,
    thickness: f32,
    dash_px: i32,
    gap_px: i32,
    rgba: [u8; 4],
) {
    let step = (dash_px + gap_px).max(4);
    let mut x = left;
    while x < right {
        let seg_end = (x + dash_px).min(right);
        draw_thick_line(buf, w, h, x as f32, top as f32, seg_end as f32, top as f32, thickness, rgba);
        draw_thick_line(
            buf,
            w,
            h,
            x as f32,
            bottom as f32,
            seg_end as f32,
            bottom as f32,
            thickness,
            rgba,
        );
        x += step;
    }
    let mut y = top;
    while y < bottom {
        let seg_end = (y + dash_px).min(bottom);
        draw_thick_line(buf, w, h, left as f32, y as f32, left as f32, seg_end as f32, thickness, rgba);
        draw_thick_line(
            buf,
            w,
            h,
            right as f32,
            y as f32,
            right as f32,
            seg_end as f32,
            thickness,
            rgba,
        );
        y += step;
    }
}

fn draw_crosshair(
    buf: &mut [u8],
    w: usize,
    h: usize,
    cx: i32,
    cy: i32,
    dpi_scale: f32,
    rgba: [u8; 4],
) {
    let arm = (16.0 * dpi_scale).round();
    let gap = (4.0 * dpi_scale).round();
    let thick = (2.2 * dpi_scale).max(2.0);
    for (x0, y0, x1, y1) in [
        (cx as f32 - arm, cy as f32, cx as f32 - gap, cy as f32),
        (cx as f32 + gap, cy as f32, cx as f32 + arm, cy as f32),
        (cx as f32, cy as f32 - arm, cx as f32, cy as f32 - gap),
        (cx as f32, cy as f32 + gap, cx as f32, cy as f32 + arm),
    ] {
        draw_thick_line(buf, w, h, x0, y0, x1, y1, thick + 2.0, COL_HALO_DARK);
        draw_thick_line(buf, w, h, x0, y0, x1, y1, thick, rgba);
    }
    draw_filled_circle(buf, w, h, cx as f32, cy as f32, (2.8 * dpi_scale).max(2.0), rgba);
}

fn ascii_glyph_5x7(ch: char) -> [u8; 7] {
    match ch.to_ascii_uppercase() {
        'A' => [0b01110, 0b10001, 0b10001, 0b11111, 0b10001, 0b10001, 0b10001],
        'B' => [0b11110, 0b10001, 0b10001, 0b11110, 0b10001, 0b10001, 0b11110],
        'C' => [0b01110, 0b10001, 0b10000, 0b10000, 0b10000, 0b10001, 0b01110],
        'D' => [0b11110, 0b10001, 0b10001, 0b10001, 0b10001, 0b10001, 0b11110],
        'E' => [0b11111, 0b10000, 0b10000, 0b11110, 0b10000, 0b10000, 0b11111],
        'F' => [0b11111, 0b10000, 0b10000, 0b11110, 0b10000, 0b10000, 0b10000],
        'G' => [0b01110, 0b10001, 0b10000, 0b10111, 0b10001, 0b10001, 0b01110],
        'H' => [0b10001, 0b10001, 0b10001, 0b11111, 0b10001, 0b10001, 0b10001],
        'I' => [0b01110, 0b00100, 0b00100, 0b00100, 0b00100, 0b00100, 0b01110],
        'J' => [0b00111, 0b00010, 0b00010, 0b00010, 0b10010, 0b10010, 0b01100],
        'K' => [0b10001, 0b10010, 0b10100, 0b11000, 0b10100, 0b10010, 0b10001],
        'L' => [0b10000, 0b10000, 0b10000, 0b10000, 0b10000, 0b10000, 0b11111],
        'M' => [0b10001, 0b11011, 0b10101, 0b10001, 0b10001, 0b10001, 0b10001],
        'N' => [0b10001, 0b11001, 0b10101, 0b10011, 0b10001, 0b10001, 0b10001],
        'O' => [0b01110, 0b10001, 0b10001, 0b10001, 0b10001, 0b10001, 0b01110],
        'P' => [0b11110, 0b10001, 0b10001, 0b11110, 0b10000, 0b10000, 0b10000],
        'Q' => [0b01110, 0b10001, 0b10001, 0b10001, 0b10101, 0b10010, 0b01101],
        'R' => [0b11110, 0b10001, 0b10001, 0b11110, 0b10100, 0b10010, 0b10001],
        'S' => [0b01111, 0b10000, 0b10000, 0b01110, 0b00001, 0b00001, 0b11110],
        'T' => [0b11111, 0b00100, 0b00100, 0b00100, 0b00100, 0b00100, 0b00100],
        'U' => [0b10001, 0b10001, 0b10001, 0b10001, 0b10001, 0b10001, 0b01110],
        'V' => [0b10001, 0b10001, 0b10001, 0b10001, 0b10001, 0b01010, 0b00100],
        'W' => [0b10001, 0b10001, 0b10001, 0b10101, 0b10101, 0b11011, 0b10001],
        'X' => [0b10001, 0b10001, 0b01010, 0b00100, 0b01010, 0b10001, 0b10001],
        'Y' => [0b10001, 0b10001, 0b01010, 0b00100, 0b00100, 0b00100, 0b00100],
        'Z' => [0b11111, 0b00001, 0b00010, 0b00100, 0b01000, 0b10000, 0b11111],
        '0' => [0b01110, 0b10001, 0b10011, 0b10101, 0b11001, 0b10001, 0b01110],
        '1' => [0b00100, 0b01100, 0b00100, 0b00100, 0b00100, 0b00100, 0b01110],
        '2' => [0b01110, 0b10001, 0b00001, 0b00110, 0b01000, 0b10000, 0b11111],
        '3' => [0b11110, 0b00001, 0b00001, 0b01110, 0b00001, 0b00001, 0b11110],
        '4' => [0b00010, 0b00110, 0b01010, 0b10010, 0b11111, 0b00010, 0b00010],
        '5' => [0b11111, 0b10000, 0b10000, 0b11110, 0b00001, 0b00001, 0b11110],
        '6' => [0b01110, 0b10000, 0b10000, 0b11110, 0b10001, 0b10001, 0b01110],
        '7' => [0b11111, 0b00001, 0b00010, 0b00100, 0b01000, 0b01000, 0b01000],
        '8' => [0b01110, 0b10001, 0b10001, 0b01110, 0b10001, 0b10001, 0b01110],
        '9' => [0b01110, 0b10001, 0b10001, 0b01111, 0b00001, 0b00001, 0b01110],
        '[' => [0b01110, 0b01000, 0b01000, 0b01000, 0b01000, 0b01000, 0b01110],
        ']' => [0b01110, 0b00010, 0b00010, 0b00010, 0b00010, 0b00010, 0b01110],
        '(' => [0b00100, 0b01000, 0b10000, 0b10000, 0b10000, 0b01000, 0b00100],
        ')' => [0b00100, 0b00010, 0b00001, 0b00001, 0b00001, 0b00010, 0b00100],
        '-' => [0b00000, 0b00000, 0b00000, 0b11111, 0b00000, 0b00000, 0b00000],
        '_' => [0b00000, 0b00000, 0b00000, 0b00000, 0b00000, 0b00000, 0b11111],
        ':' => [0b00000, 0b00100, 0b00100, 0b00000, 0b00100, 0b00100, 0b00000],
        '.' => [0b00000, 0b00000, 0b00000, 0b00000, 0b00000, 0b00100, 0b00100],
        ',' => [0b00000, 0b00000, 0b00000, 0b00000, 0b00100, 0b00100, 0b01000],
        '#' => [0b01010, 0b11111, 0b01010, 0b01010, 0b11111, 0b01010, 0b00000],
        '"' => [0b01010, 0b01010, 0b01010, 0b00000, 0b00000, 0b00000, 0b00000],
        '\'' => [0b00100, 0b00100, 0b00100, 0b00000, 0b00000, 0b00000, 0b00000],
        '/' => [0b00001, 0b00010, 0b00010, 0b00100, 0b01000, 0b01000, 0b10000],
        '!' => [0b00100, 0b00100, 0b00100, 0b00100, 0b00100, 0b00000, 0b00100],
        '·' | '•' => [0b00000, 0b00000, 0b00110, 0b00110, 0b00000, 0b00000, 0b00000],
        '—' | '–' => [0b00000, 0b00000, 0b00000, 0b11111, 0b00000, 0b00000, 0b00000],
        ' ' => [0b00000; 7],
        _ => [0b00000, 0b01110, 0b00001, 0b00110, 0b00100, 0b00000, 0b00100],
    }
}

fn draw_text_bitmap(
    buf: &mut [u8],
    w: usize,
    h: usize,
    x: i32,
    y: i32,
    text: &str,
    scale: i32,
    rgba: [u8; 4],
) {
    let sc = scale.max(1);
    let mut cx = x;
    for ch in text.chars() {
        let rows = ascii_glyph_5x7(ch);
        for (ry, bits) in rows.iter().enumerate() {
            for rx in 0..5i32 {
                if (bits & (1u8 << (4 - rx))) != 0 {
                    for sy in 0..sc {
                        for sx in 0..sc {
                            blend_premul(buf, w, h, cx + rx * sc + sx, y + ry as i32 * sc + sy, rgba, 1.0);
                        }
                    }
                }
            }
        }
        cx += 6 * sc;
    }
}

#[allow(clippy::too_many_arguments)]
fn draw_callout_pill(
    buf: &mut [u8],
    w: usize,
    h: usize,
    origin_x: i32,
    origin_y: i32,
    desired_x: i32,
    desired_y: i32,
    text: &str,
    dpi_scale: f32,
    accent: [u8; 4],
    theme: &HudTheme,
) -> (i32, i32, i32, i32) {
    let sc = (dpi_scale * 1.8).round().max(2.0) as i32;
    let clipped_txt: String = text.chars().take(60).collect();
    let glyphs = clipped_txt.chars().count().max(1) as i32;
    let pad_x = 14 * sc / 2;
    let pad_y = 8 * sc / 2;
    let pill_w = glyphs * 6 * sc + pad_x * 2;
    let pill_h = 7 * sc + pad_y * 2;
    let clamped = clamp_label_rect(
        desired_x,
        desired_y,
        pill_w,
        pill_h,
        origin_x,
        origin_y,
        w as i32,
        h as i32,
        8,
    );
    let lx0 = clamped.0 - origin_x;
    let ly0 = clamped.1 - origin_y;
    let lx1 = clamped.2 - origin_x;
    let ly1 = clamped.3 - origin_y;
    let rad = (pill_h as f32) * 0.48;
    // Soft shadow halo + Liquid Glass translucent body + specular inner rim + accent border
    draw_rounded_rect_stroke(buf, w, h, lx0 - 1, ly0 - 1, lx1 + 1, ly1 + 1, rad + 1.0, 2.5, theme.halo);
    draw_rounded_rect_fill(buf, w, h, lx0, ly0, lx1, ly1, rad, theme.pill_bg);
    draw_rounded_rect_stroke(
        buf,
        w,
        h,
        lx0 + 1,
        ly0 + 1,
        lx1 - 1,
        ly1 - 1,
        (rad - 1.0).max(2.0),
        1.2,
        theme.pill_rim,
    );
    draw_rounded_rect_stroke(buf, w, h, lx0, ly0, lx1, ly1, rad, 1.8, accent);
    draw_text_bitmap(buf, w, h, lx0 + pad_x, ly0 + pad_y, &clipped_txt, sc, theme.ink);
    clamped
}

pub fn render_guide_scene(
    w: usize,
    h: usize,
    origin_x: i32,
    origin_y: i32,
    dpi_scale: f32,
    steps: &[GuideStepSpec],
) -> (Vec<u8>, Vec<(i32, i32, i32, i32)>) {
    render_guide_scene_themed(w, h, origin_x, origin_y, dpi_scale, steps, &HudTheme::default())
}

pub fn render_guide_scene_themed(
    w: usize,
    h: usize,
    origin_x: i32,
    origin_y: i32,
    dpi_scale: f32,
    steps: &[GuideStepSpec],
    theme: &HudTheme,
) -> (Vec<u8>, Vec<(i32, i32, i32, i32)>) {
    let mut buf = vec![0u8; w.saturating_mul(h).saturating_mul(4)];
    let mut clamped_labels = Vec::with_capacity(steps.len());
    if w == 0 || h == 0 || buf.is_empty() {
        return (buf, clamped_labels);
    }
    let scale = dpi_scale.clamp(0.75, 3.0);
    for st in steps {
        let bx0 = st.bbox.0 - origin_x;
        let by0 = st.bbox.1 - origin_y;
        let bx1 = st.bbox.2 - origin_x;
        let by1 = st.bbox.3 - origin_y;
        let corner_r = 10.0 * scale;
        draw_rounded_rect_stroke(&mut buf, w, h, bx0, by0, bx1, by1, corner_r, 5.2 * scale, theme.halo);
        draw_rounded_rect_stroke(&mut buf, w, h, bx0, by0, bx1, by1, corner_r, 2.8 * scale, theme.accent_bright);
        draw_rounded_rect_stroke(
            &mut buf,
            w,
            h,
            bx0 + 1,
            by0 + 1,
            bx1 - 1,
            by1 - 1,
            (corner_r - 1.0).max(2.0),
            1.1 * scale,
            theme.pill_rim,
        );

        let af = (st.arrow_from.0 - origin_x, st.arrow_from.1 - origin_y);
        let at = (st.arrow_to.0 - origin_x, st.arrow_to.1 - origin_y);
        draw_arrow(&mut buf, w, h, af, at, scale, theme.accent_bright);

        let badge_r = (11.5 * scale).round();
        let badge_rect = clamp_label_rect(
            st.bbox.0 - (badge_r as i32),
            st.bbox.1 - (badge_r as i32),
            (badge_r * 2.0) as i32,
            (badge_r * 2.0) as i32,
            origin_x,
            origin_y,
            w as i32,
            h as i32,
            4,
        );
        let bcx = (badge_rect.0 + badge_rect.2) as f32 * 0.5 - origin_x as f32;
        let bcy = (badge_rect.1 + badge_rect.3) as f32 * 0.5 - origin_y as f32;
        draw_filled_circle(&mut buf, w, h, bcx, bcy, badge_r + 2.0, theme.halo);
        draw_filled_circle(&mut buf, w, h, bcx, bcy, badge_r, theme.accent_bright);
        let num_str = st.step_number.to_string();
        let sc = scale.round().max(1.0) as i32;
        let tw = (num_str.len() as i32) * 6 * sc - sc;
        let th = 7 * sc;
        draw_text_bitmap(
            &mut buf,
            w,
            h,
            bcx as i32 - tw / 2,
            bcy as i32 - th / 2,
            &num_str,
            sc,
            theme.step_ink,
        );

        let desired_x = st.bbox.0;
        let desired_y = st.bbox.1 - (38.0 * scale) as i32;
        let lbl = if st.label.is_empty() {
            format!("Step {}", st.step_number)
        } else {
            format!("{}. {}", st.step_number, st.label)
        };
        let clamped = draw_callout_pill(
            &mut buf,
            w,
            h,
            origin_x,
            origin_y,
            desired_x,
            desired_y,
            &lbl,
            scale,
            theme.accent_bright,
            theme,
        );
        clamped_labels.push(clamped);
    }
    (buf, clamped_labels)
}

pub fn render_dry_run_scene(
    w: usize,
    h: usize,
    origin_x: i32,
    origin_y: i32,
    dpi_scale: f32,
    spec: &DryRunSpec,
) -> (Vec<u8>, (i32, i32, i32, i32)) {
    render_dry_run_scene_themed(w, h, origin_x, origin_y, dpi_scale, spec, &HudTheme::default())
}

pub fn render_dry_run_scene_themed(
    w: usize,
    h: usize,
    origin_x: i32,
    origin_y: i32,
    dpi_scale: f32,
    spec: &DryRunSpec,
    theme: &HudTheme,
) -> (Vec<u8>, (i32, i32, i32, i32)) {
    let mut buf = vec![0u8; w.saturating_mul(h).saturating_mul(4)];
    if w == 0 || h == 0 || buf.is_empty() {
        return (buf, (0, 0, 0, 0));
    }
    let scale = dpi_scale.clamp(0.75, 3.0);
    let accent = if spec.is_red {
        theme.danger
    } else {
        theme.accent_bright
    };
    let bx0 = spec.bbox.0 - origin_x;
    let by0 = spec.bbox.1 - origin_y;
    let bx1 = spec.bbox.2 - origin_x;
    let by1 = spec.bbox.3 - origin_y;
    draw_dashed_rect(
        &mut buf,
        w,
        h,
        bx0,
        by0,
        bx1,
        by1,
        (2.5 * scale).max(2.0),
        (8.0 * scale).round() as i32,
        (5.0 * scale).round() as i32,
        accent,
    );
    draw_crosshair(
        &mut buf,
        w,
        h,
        spec.target_coords.0 - origin_x,
        spec.target_coords.1 - origin_y,
        scale,
        accent,
    );
    let clamped = draw_callout_pill(
        &mut buf,
        w,
        h,
        origin_x,
        origin_y,
        spec.bbox.0,
        spec.bbox.1 - (40.0 * scale) as i32,
        &spec.caption,
        scale,
        accent,
        theme,
    );
    (buf, clamped)
}

pub fn render_drive_scene(
    w: usize,
    h: usize,
    origin_x: i32,
    origin_y: i32,
    dpi_scale: f32,
    label: &str,
) -> (Vec<u8>, (i32, i32, i32, i32)) {
    render_drive_scene_themed(w, h, origin_x, origin_y, dpi_scale, label, &HudTheme::default())
}

pub fn render_drive_scene_themed(
    w: usize,
    h: usize,
    origin_x: i32,
    origin_y: i32,
    dpi_scale: f32,
    label: &str,
    theme: &HudTheme,
) -> (Vec<u8>, (i32, i32, i32, i32)) {
    let mut buf = vec![0u8; w.saturating_mul(h).saturating_mul(4)];
    if w == 0 || h == 0 || buf.is_empty() {
        return (buf, (0, 0, 0, 0));
    }
    let scale = dpi_scale.clamp(0.75, 3.0);
    let border = (2.8 * scale).round();
    draw_rounded_rect_stroke(
        &mut buf,
        w,
        h,
        1,
        1,
        w as i32 - 2,
        h as i32 - 2,
        10.0 * scale,
        border,
        theme.accent_bright,
    );
    let pill = draw_callout_pill(
        &mut buf,
        w,
        h,
        origin_x,
        origin_y,
        origin_x + (w as i32 / 2) - 130,
        origin_y + 12,
        label,
        scale,
        theme.accent_bright,
        theme,
    );
    (buf, pill)
}

/// Render a click-through secondary virtual pointer arrow & optional label pill.
pub fn render_virtual_pointer_scene_themed(
    w: usize,
    h: usize,
    origin_x: i32,
    origin_y: i32,
    dpi_scale: f32,
    spec: &VirtualPointerSpec,
    theme: &HudTheme,
) -> (Vec<u8>, (i32, i32, i32, i32)) {
    let mut buf = vec![0u8; w.saturating_mul(h).saturating_mul(4)];
    if w == 0 || h == 0 || buf.is_empty() {
        return (buf, (0, 0, 0, 0));
    }
    let scale = dpi_scale.clamp(0.75, 3.0);
    let px = (spec.x - origin_x).clamp(0, w.saturating_sub(1) as i32);
    let py = (spec.y - origin_y).clamp(0, h.saturating_sub(1) as i32);
    let sz = (22.0 * scale).round();

    // Subtle targeting ring at hotspot
    draw_filled_circle(&mut buf, w, h, px as f32, py as f32, 4.5 * scale, theme.halo);
    draw_filled_circle(&mut buf, w, h, px as f32, py as f32, 2.8 * scale, theme.accent_bright);

    // Arrowhead triangle with dark halo
    let tip = (px as f32, py as f32);
    let p1 = (px as f32, py as f32 + sz);
    let p2 = (px as f32 + sz * 0.72, py as f32 + sz * 0.62);
    draw_filled_triangle(
        &mut buf,
        w,
        h,
        (tip.0 - 1.5, tip.1 - 1.5),
        (p1.0 - 1.5, p1.1 + 2.0),
        (p2.0 + 2.0, p2.1 + 1.0),
        theme.halo,
    );
    draw_filled_triangle(&mut buf, w, h, tip, p1, p2, theme.accent_bright);

    let lbl = if spec.label.trim().is_empty() {
        "Sushi"
    } else {
        spec.label.trim()
    };
    let clamped = draw_callout_pill(
        &mut buf,
        w,
        h,
        origin_x,
        origin_y,
        spec.x + (sz * 0.9) as i32,
        spec.y + (sz * 0.35) as i32,
        lbl,
        scale,
        theme.accent_bright,
        theme,
    );
    (buf, clamped)
}

#[cfg(windows)]
mod win32_hud {
    use super::*;
    use core::ffi::c_void;
    use std::cell::RefCell;
    use windows::Win32::Foundation::{COLORREF, HINSTANCE, HWND, LPARAM, LRESULT, POINT, SIZE, WPARAM};
    use windows::Win32::Graphics::Gdi::*;
    use windows::Win32::System::LibraryLoader::GetModuleHandleW;
    use windows::Win32::UI::HiDpi::{
        DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2, GetDpiForMonitor, MDT_EFFECTIVE_DPI,
        SetThreadDpiAwarenessContext,
    };
    use windows::Win32::UI::WindowsAndMessaging::*;
    use windows::core::PCWSTR;

    const WM_APP_HUD_UPDATE: u32 = WM_APP + 41;
    const WM_APP_HUD_QUIT: u32 = WM_APP + 42;

    thread_local! {
        static SHARED_SCENE: RefCell<Option<Arc<Mutex<HudScene>>>> = const { RefCell::new(None) };
        static SHARED_THEME: RefCell<Option<Arc<Mutex<HudTheme>>>> = const { RefCell::new(None) };
    }

    pub(crate) fn query_virtual_bounds() -> (i32, i32, usize, usize, f32) {
        unsafe {
            let prev = SetThreadDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2);
            let mut vx = GetSystemMetrics(SM_XVIRTUALSCREEN);
            let mut vy = GetSystemMetrics(SM_YVIRTUALSCREEN);
            let mut vw = GetSystemMetrics(SM_CXVIRTUALSCREEN);
            let mut vh = GetSystemMetrics(SM_CYVIRTUALSCREEN);
            if vw <= 0 || vh <= 0 {
                vx = 0;
                vy = 0;
                vw = GetSystemMetrics(SM_CXSCREEN).max(1);
                vh = GetSystemMetrics(SM_CYSCREEN).max(1);
            }
            let mut dpi_scale = 1.0f32;
            let hmon = MonitorFromPoint(POINT { x: vx + vw / 2, y: vy + vh / 2 }, MONITOR_DEFAULTTOPRIMARY);
            if !hmon.is_invalid() {
                let mut dx = 96u32;
                let mut dy = 96u32;
                if GetDpiForMonitor(hmon, MDT_EFFECTIVE_DPI, &mut dx, &mut dy).is_ok() && dx > 0 {
                    dpi_scale = (dx as f32 / 96.0).clamp(1.0, 3.0);
                }
            }
            if !prev.is_invalid() {
                let _ = SetThreadDpiAwarenessContext(prev);
            }
            (vx, vy, vw as usize, vh as usize, dpi_scale)
        }
    }

    fn blit_scene(hwnd: HWND, scene: &HudScene, theme: &HudTheme) {
        unsafe {
            if matches!(scene, HudScene::Empty) {
                let _ = ShowWindow(hwnd, SW_HIDE);
                return;
            }
            let (vx, vy, vw, vh, dpi) = query_virtual_bounds();
            let bgra = match scene {
                HudScene::Empty => return,
                HudScene::Guide(steps) => render_guide_scene_themed(vw, vh, vx, vy, dpi, steps, theme).0,
                HudScene::DryRun(spec) => render_dry_run_scene_themed(vw, vh, vx, vy, dpi, spec, theme).0,
                HudScene::Drive(lbl) => render_drive_scene_themed(vw, vh, vx, vy, dpi, lbl, theme).0,
                HudScene::VirtualPointer(spec) => {
                    render_virtual_pointer_scene_themed(vw, vh, vx, vy, dpi, spec, theme).0
                }
            };
            let bmi = BITMAPINFO {
                bmiHeader: BITMAPINFOHEADER {
                    biSize: std::mem::size_of::<BITMAPINFOHEADER>() as u32,
                    biWidth: vw as i32,
                    biHeight: -(vh as i32),
                    biPlanes: 1,
                    biBitCount: 32,
                    ..Default::default()
                },
                ..Default::default()
            };
            let scr = GetDC(None);
            if scr.is_invalid() {
                return;
            }
            let mem = CreateCompatibleDC(Some(scr));
            if mem.is_invalid() {
                let _ = ReleaseDC(None, scr);
                return;
            }
            let mut bits: *mut c_void = core::ptr::null_mut();
            if let Ok(hbmp) = CreateDIBSection(Some(mem), &bmi, DIB_RGB_COLORS, &mut bits, None, 0) {
                if !bits.is_null() {
                    std::ptr::copy_nonoverlapping(bgra.as_ptr(), bits as *mut u8, bgra.len());
                    let old = SelectObject(mem, HGDIOBJ(hbmp.0));
                    let mut dst_pt = POINT { x: vx, y: vy };
                    let mut sz = SIZE {
                        cx: vw as i32,
                        cy: vh as i32,
                    };
                    let mut src_pt = POINT { x: 0, y: 0 };
                    let blend = BLENDFUNCTION {
                        BlendOp: AC_SRC_OVER as u8,
                        BlendFlags: 0,
                        SourceConstantAlpha: 255,
                        AlphaFormat: AC_SRC_ALPHA as u8,
                    };
                    let _ = SetWindowPos(
                        hwnd,
                        Some(HWND_TOPMOST),
                        vx,
                        vy,
                        vw as i32,
                        vh as i32,
                        SWP_NOACTIVATE | SWP_SHOWWINDOW,
                    );
                    let _ = UpdateLayeredWindow(
                        hwnd,
                        Some(scr),
                        Some(&mut dst_pt),
                        Some(&mut sz),
                        Some(mem),
                        Some(&mut src_pt),
                        COLORREF(0),
                        Some(&blend),
                        ULW_ALPHA,
                    );
                    let _ = SelectObject(mem, old);
                }
                let _ = DeleteObject(HGDIOBJ(hbmp.0));
            }
            let _ = DeleteDC(mem);
            let _ = ReleaseDC(None, scr);
        }
    }

    unsafe extern "system" fn hud_wndproc(
        hwnd: HWND,
        msg: u32,
        wparam: WPARAM,
        lparam: LPARAM,
    ) -> LRESULT {
        match msg {
            WM_NCHITTEST => LRESULT(super::HTTRANSPARENT),
            WM_MOUSEACTIVATE => LRESULT(MA_NOACTIVATE as isize),
            WM_PAINT => {
                let mut ps = PAINTSTRUCT::default();
                unsafe {
                    let hdc = BeginPaint(hwnd, &mut ps);
                    if !hdc.is_invalid() {
                        let _ = EndPaint(hwnd, &ps);
                    }
                }
                LRESULT(0)
            }
            WM_APP_HUD_UPDATE => {
                let active_theme = SHARED_THEME.with(|tslot| {
                    tslot
                        .borrow()
                        .as_ref()
                        .and_then(|arc| arc.lock().ok().map(|g| *g))
                        .unwrap_or_default()
                });
                SHARED_SCENE.with(|slot| {
                    if let Some(arc) = slot.borrow().as_ref()
                        && let Ok(guard) = arc.lock()
                    {
                        blit_scene(hwnd, &guard, &active_theme);
                    }
                });
                LRESULT(0)
            }
            WM_APP_HUD_QUIT => {
                unsafe {
                    let _ = DestroyWindow(hwnd);
                }
                LRESULT(0)
            }
            WM_DESTROY => {
                unsafe {
                    PostQuitMessage(0);
                }
                LRESULT(0)
            }
            _ => unsafe { DefWindowProcW(hwnd, msg, wparam, lparam) },
        }
    }

    pub struct Win32HudHandle {
        hwnd_raw: isize,
        thread: Option<JoinHandle<()>>,
    }

    impl Win32HudHandle {
        pub fn spawn(scene: Arc<Mutex<HudScene>>, theme: Arc<Mutex<HudTheme>>) -> Result<Self, String> {
            let (tx, rx) = mpsc::sync_channel::<Result<isize, String>>(1);
            let handle = thread::Builder::new()
                .name("sushi-hud-overlay".to_string())
                .spawn(move || {
                    SHARED_SCENE.with(|s| {
                        *s.borrow_mut() = Some(scene);
                    });
                    SHARED_THEME.with(|t| {
                        *t.borrow_mut() = Some(theme);
                    });
                    unsafe {
                        let _ = SetThreadDpiAwarenessContext(
                            DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2,
                        );
                        let hinst = GetModuleHandleW(None).unwrap_or_default();
                        let tid = windows::Win32::System::Threading::GetCurrentThreadId();
                        let cls_utf16: Vec<u16> = format!("SushiHudOverlay_{tid}\0")
                            .encode_utf16()
                            .collect();
                        let title_utf16: Vec<u16> = "SushiHudOverlay\0".encode_utf16().collect();
                        let wc = WNDCLASSEXW {
                            cbSize: std::mem::size_of::<WNDCLASSEXW>() as u32,
                            lpfnWndProc: Some(hud_wndproc),
                            hInstance: HINSTANCE(hinst.0),
                            lpszClassName: PCWSTR(cls_utf16.as_ptr()),
                            ..Default::default()
                        };
                        let _ = RegisterClassExW(&wc);
                        let (vx, vy, vw, vh, _) = query_virtual_bounds();
                        let initial_ex = WINDOW_EX_STYLE(super::HUD_EX_STYLE & !super::WS_EX_LAYERED);
                        let hwnd = CreateWindowExW(
                            initial_ex,
                            PCWSTR(cls_utf16.as_ptr()),
                            PCWSTR(title_utf16.as_ptr()),
                            WS_POPUP,
                            vx,
                            vy,
                            vw as i32,
                            vh as i32,
                            None,
                            None,
                            Some(HINSTANCE(hinst.0)),
                            None,
                        );
                        let Ok(hwnd) = hwnd else {
                            let _ = tx.send(Err("CreateWindowExW failed for SushiHudOverlay".to_string()));
                            return;
                        };
                        let _ = SetWindowDisplayAffinity(
                            hwnd,
                            WINDOW_DISPLAY_AFFINITY(super::WDA_EXCLUDEFROMCAPTURE),
                        );
                        let _ = SetWindowLongPtrW(hwnd, GWL_EXSTYLE, super::HUD_EX_STYLE as isize);
                        let _ = tx.send(Ok(hwnd.0 as isize));

                        let mut msg = MSG::default();
                        while GetMessageW(&mut msg, None, 0, 0).as_bool() {
                            let _ = TranslateMessage(&msg);
                            DispatchMessageW(&msg);
                        }
                        let _ = UnregisterClassW(PCWSTR(cls_utf16.as_ptr()), Some(HINSTANCE(hinst.0)));
                    }
                    SHARED_SCENE.with(|s| {
                        *s.borrow_mut() = None;
                    });
                })
                .map_err(|e| format!("Failed to spawn HUD thread: {e}"))?;

            let hwnd_raw = rx
                .recv()
                .map_err(|_| "HUD thread aborted during startup".to_string())??;
            Ok(Self {
                hwnd_raw,
                thread: Some(handle),
            })
        }

        pub fn hwnd(&self) -> isize {
            self.hwnd_raw
        }

        pub fn post_update(&self) {
            if self.hwnd_raw != 0 {
                unsafe {
                    let _ = PostMessageW(
                        Some(HWND(self.hwnd_raw as *mut c_void)),
                        WM_APP_HUD_UPDATE,
                        WPARAM(0),
                        LPARAM(0),
                    );
                }
            }
        }

        pub fn shutdown(&mut self) {
            if self.hwnd_raw != 0 {
                unsafe {
                    let _ = PostMessageW(
                        Some(HWND(self.hwnd_raw as *mut c_void)),
                        WM_APP_HUD_QUIT,
                        WPARAM(0),
                        LPARAM(0),
                    );
                }
                self.hwnd_raw = 0;
            }
            if let Some(h) = self.thread.take() {
                let _ = h.join();
            }
        }
    }
}

#[cfg(not(windows))]
mod win32_hud {
    use super::*;

    pub(crate) fn query_virtual_bounds() -> (i32, i32, usize, usize, f32) {
        (0, 0, 1920, 1080, 1.0)
    }

    pub struct Win32HudHandle;
    impl Win32HudHandle {
        pub fn spawn(_scene: Arc<Mutex<HudScene>>, _theme: Arc<Mutex<HudTheme>>) -> Result<Self, String> {
            Ok(Self)
        }
        pub fn hwnd(&self) -> isize {
            0
        }
        pub fn post_update(&self) {}
        pub fn shutdown(&mut self) {}
    }
}

/// Native Windows 10 click-through layered HUD overlay (`GUIDE`, `DRY_RUN`, `DRIVE` border).
#[pyclass(name = "NativeHudOverlay")]
pub struct NativeHudOverlay {
    headless: bool,
    scene: Arc<Mutex<HudScene>>,
    theme: Arc<Mutex<HudTheme>>,
    win32: Mutex<Option<win32_hud::Win32HudHandle>>,
    visible: AtomicBool,
    mode_label: Mutex<String>,
    last_clamped_labels: Mutex<Vec<(i32, i32, i32, i32)>>,
}

impl NativeHudOverlay {
    fn current_theme(&self) -> HudTheme {
        self.theme.lock().map(|g| *g).unwrap_or_default()
    }

    fn ensure_win32(&self) -> Result<(), String> {
        if self.headless {
            return Ok(());
        }
        let mut g = self
            .win32
            .lock()
            .map_err(|_| "RuntimeError: HUD lock poisoned".to_string())?;
        if g.is_none() {
            *g = Some(win32_hud::Win32HudHandle::spawn(
                Arc::clone(&self.scene),
                Arc::clone(&self.theme),
            )?);
        }
        Ok(())
    }

    fn update_scene(&self, scene: HudScene, mode_str: &str, labels: Vec<(i32, i32, i32, i32)>) -> Result<(), String> {
        let is_vis = !matches!(scene, HudScene::Empty);
        if is_vis {
            self.ensure_win32()?;
        }
        if let Ok(mut sg) = self.scene.lock() {
            *sg = scene;
        }
        if let Ok(mut mg) = self.mode_label.lock() {
            *mg = mode_str.to_string();
        }
        if let Ok(mut lg) = self.last_clamped_labels.lock() {
            *lg = labels;
        }
        self.visible.store(is_vis, Ordering::Release);
        if let Ok(g) = self.win32.lock()
            && let Some(h) = g.as_ref()
        {
            h.post_update();
        }
        Ok(())
    }
}

#[pymethods]
impl NativeHudOverlay {
    #[new]
    #[pyo3(signature = (headless = false))]
    fn new(headless: bool) -> Self {
        Self {
            headless,
            scene: Arc::new(Mutex::new(HudScene::Empty)),
            theme: Arc::new(Mutex::new(HudTheme::default())),
            win32: Mutex::new(None),
            visible: AtomicBool::new(false),
            mode_label: Mutex::new("idle".to_string()),
            last_clamped_labels: Mutex::new(Vec::new()),
        }
    }

    #[pyo3(signature = (accent = "teal", appearance = "dark"))]
    fn set_theme(&self, accent: &str, appearance: &str) -> PyResult<()> {
        let next = HudTheme::from_names(accent, appearance);
        if let Ok(mut tg) = self.theme.lock() {
            *tg = next;
        }
        if self.visible.load(Ordering::Acquire)
            && let Ok(g) = self.win32.lock()
            && let Some(h) = g.as_ref()
        {
            h.post_update();
        }
        Ok(())
    }

    #[getter]
    fn theme_info(&self) -> (String, String) {
        let t = self.current_theme();
        (t.accent_key.to_string(), t.appearance_key.to_string())
    }

    /// Show GUIDE mode steps: `(left, top, right, bottom, ax0, ay0, ax1, ay1, step_num, label)`.
    #[pyo3(signature = (steps, monitor_bounds = None, dpi_scale = None))]
    fn show_guide_steps(
        &self,
        steps: Vec<(i32, i32, i32, i32, i32, i32, i32, i32, u32, String)>,
        monitor_bounds: Option<(i32, i32, usize, usize)>,
        dpi_scale: Option<f32>,
    ) -> PyResult<Vec<(i32, i32, i32, i32)>> {
        if steps.is_empty() {
            self.clear()?;
            return Ok(Vec::new());
        }
        let specs: Vec<GuideStepSpec> = steps
            .into_iter()
            .map(|(l, t, r, b, afx, afy, atx, aty, num, label)| GuideStepSpec {
                bbox: (l, t, r, b),
                arrow_from: (afx, afy),
                arrow_to: (atx, aty),
                step_number: num.max(1),
                label,
            })
            .collect();
        let (mx, my, mw, mh, def_dpi) = match monitor_bounds {
            Some((x, y, w, h)) => (x, y, w.max(1), h.max(1), dpi_scale.unwrap_or(1.0)),
            None => win32_hud::query_virtual_bounds(),
        };
        let eff_dpi = dpi_scale.unwrap_or(def_dpi);
        let theme = self.current_theme();
        let (_, labels) = render_guide_scene_themed(mw, mh, mx, my, eff_dpi, &specs, &theme);
        self.update_scene(HudScene::Guide(specs), "guide", labels.clone())
            .map_err(crate::error)?;
        Ok(labels)
    }

    /// Show DRY_RUN dashed outline + crosshair + planned action caption.
    #[pyo3(signature = (bbox_screen, target_coords, caption, is_red = false, monitor_bounds = None, dpi_scale = None))]
    fn show_dry_run_marker(
        &self,
        bbox_screen: (i32, i32, i32, i32),
        target_coords: (i32, i32),
        caption: &str,
        is_red: bool,
        monitor_bounds: Option<(i32, i32, usize, usize)>,
        dpi_scale: Option<f32>,
    ) -> PyResult<(i32, i32, i32, i32)> {
        let spec = DryRunSpec {
            bbox: bbox_screen,
            target_coords,
            caption: caption.to_string(),
            is_red,
        };
        let (mx, my, mw, mh, def_dpi) = match monitor_bounds {
            Some((x, y, w, h)) => (x, y, w.max(1), h.max(1), dpi_scale.unwrap_or(1.0)),
            None => win32_hud::query_virtual_bounds(),
        };
        let eff_dpi = dpi_scale.unwrap_or(def_dpi);
        let theme = self.current_theme();
        let (_, label_rect) = render_dry_run_scene_themed(mw, mh, mx, my, eff_dpi, &spec, &theme);
        self.update_scene(HudScene::DryRun(spec), "dry_run", vec![label_rect])
            .map_err(crate::error)?;
        Ok(label_rect)
    }

    /// Show or hide the non-intrusive DRIVE mode active border & pill indicator.
    #[pyo3(signature = (active = true, label = "DRIVE ACTIVE - Escx2 STOP", monitor_bounds = None, dpi_scale = None))]
    fn show_drive_indicator(
        &self,
        active: bool,
        label: &str,
        monitor_bounds: Option<(i32, i32, usize, usize)>,
        dpi_scale: Option<f32>,
    ) -> PyResult<()> {
        if !active || crate::input_guard::ABORT_FLAG.load(Ordering::Acquire) {
            return self.clear();
        }
        let (mx, my, mw, mh, def_dpi) = match monitor_bounds {
            Some((x, y, w, h)) => (x, y, w.max(1), h.max(1), dpi_scale.unwrap_or(1.0)),
            None => win32_hud::query_virtual_bounds(),
        };
        let eff_dpi = dpi_scale.unwrap_or(def_dpi);
        let theme = self.current_theme();
        let (_, pill_rect) = render_drive_scene_themed(mw, mh, mx, my, eff_dpi, label, &theme);
        self.update_scene(HudScene::Drive(label.to_string()), "drive", vec![pill_rect])
            .map_err(crate::error)
    }

    /// Show secondary virtual pointer indicator without moving the user's physical cursor.
    #[pyo3(signature = (x, y, label = "Sushi", monitor_bounds = None, dpi_scale = None))]
    fn show_virtual_pointer(
        &self,
        x: i32,
        y: i32,
        label: &str,
        monitor_bounds: Option<(i32, i32, usize, usize)>,
        dpi_scale: Option<f32>,
    ) -> PyResult<(i32, i32, i32, i32)> {
        let spec = VirtualPointerSpec {
            x,
            y,
            label: label.to_string(),
        };
        let (mx, my, mw, mh, def_dpi) = match monitor_bounds {
            Some((bx, by, bw, bh)) => (bx, by, bw.max(1), bh.max(1), dpi_scale.unwrap_or(1.0)),
            None => win32_hud::query_virtual_bounds(),
        };
        let eff_dpi = dpi_scale.unwrap_or(def_dpi);
        let theme = self.current_theme();
        let (_, pill_rect) =
            render_virtual_pointer_scene_themed(mw, mh, mx, my, eff_dpi, &spec, &theme);
        self.update_scene(HudScene::VirtualPointer(spec), "virtual_pointer", vec![pill_rect])
            .map_err(crate::error)?;
        Ok(pill_rect)
    }

    /// Immediately clear and hide the HUD overlay.
    fn clear(&self) -> PyResult<()> {
        self.update_scene(HudScene::Empty, "idle", Vec::new())
            .map_err(crate::error)
    }

    /// Destroy the Win32 HUD window and join its thread cleanly.
    fn shutdown(&self) -> PyResult<()> {
        let _ = self.clear();
        if let Ok(mut g) = self.win32.lock()
            && let Some(mut h) = g.take()
        {
            h.shutdown();
        }
        Ok(())
    }

    #[getter]
    fn hwnd(&self) -> isize {
        self.win32
            .lock()
            .ok()
            .and_then(|g| g.as_ref().map(|h| h.hwnd()))
            .unwrap_or(0)
    }

    #[getter]
    fn ex_style(&self) -> u32 {
        HUD_EX_STYLE
    }

    #[getter]
    fn is_visible(&self) -> bool {
        self.visible.load(Ordering::Acquire)
    }

    #[getter]
    fn current_mode(&self) -> String {
        self.mode_label
            .lock()
            .map(|g| g.clone())
            .unwrap_or_else(|_| "idle".to_string())
    }

    #[getter]
    fn last_clamped_labels(&self) -> Vec<(i32, i32, i32, i32)> {
        self.last_clamped_labels
            .lock()
            .map(|g| g.clone())
            .unwrap_or_default()
    }
}

#[pyfunction]
#[pyo3(name = "hud_ex_style")]
fn hud_ex_style_py() -> u32 {
    HUD_EX_STYLE
}

#[pyfunction]
#[pyo3(name = "clamp_label_rect", signature = (x, y, w, h, mon_x, mon_y, mon_w, mon_h, margin = 8))]
#[allow(clippy::too_many_arguments)]
fn clamp_label_rect_py(
    x: i32,
    y: i32,
    w: i32,
    h: i32,
    mon_x: i32,
    mon_y: i32,
    mon_w: i32,
    mon_h: i32,
    margin: i32,
) -> (i32, i32, i32, i32) {
    clamp_label_rect(x, y, w, h, mon_x, mon_y, mon_w, mon_h, margin)
}

#[pyfunction]
#[pyo3(name = "render_guide_bgra", signature = (w, h, origin_x, origin_y, dpi_scale, steps, accent = "teal", appearance = "dark"))]
#[allow(clippy::too_many_arguments)]
fn render_guide_bgra_py(
    w: usize,
    h: usize,
    origin_x: i32,
    origin_y: i32,
    dpi_scale: f32,
    steps: Vec<(i32, i32, i32, i32, i32, i32, i32, i32, u32, String)>,
    accent: &str,
    appearance: &str,
) -> (Vec<u8>, Vec<(i32, i32, i32, i32)>) {
    let specs: Vec<GuideStepSpec> = steps
        .into_iter()
        .map(|(l, t, r, b, afx, afy, atx, aty, num, label)| GuideStepSpec {
            bbox: (l, t, r, b),
            arrow_from: (afx, afy),
            arrow_to: (atx, aty),
            step_number: num.max(1),
            label,
        })
        .collect();
    let theme = HudTheme::from_names(accent, appearance);
    render_guide_scene_themed(w, h, origin_x, origin_y, dpi_scale, &specs, &theme)
}

#[pyfunction]
#[pyo3(name = "render_dry_run_bgra", signature = (w, h, origin_x, origin_y, dpi_scale, bbox, target_coords, caption, is_red = false, accent = "teal", appearance = "dark"))]
#[allow(clippy::too_many_arguments)]
fn render_dry_run_bgra_py(
    w: usize,
    h: usize,
    origin_x: i32,
    origin_y: i32,
    dpi_scale: f32,
    bbox: (i32, i32, i32, i32),
    target_coords: (i32, i32),
    caption: &str,
    is_red: bool,
    accent: &str,
    appearance: &str,
) -> (Vec<u8>, (i32, i32, i32, i32)) {
    let spec = DryRunSpec {
        bbox,
        target_coords,
        caption: caption.to_string(),
        is_red,
    };
    let theme = HudTheme::from_names(accent, appearance);
    render_dry_run_scene_themed(w, h, origin_x, origin_y, dpi_scale, &spec, &theme)
}

#[pyfunction]
#[pyo3(name = "render_drive_bgra", signature = (w, h, origin_x, origin_y, dpi_scale, label = "Drive active · Esc twice to stop", accent = "teal", appearance = "dark"))]
#[allow(clippy::too_many_arguments)]
fn render_drive_bgra_py(
    w: usize,
    h: usize,
    origin_x: i32,
    origin_y: i32,
    dpi_scale: f32,
    label: &str,
    accent: &str,
    appearance: &str,
) -> (Vec<u8>, (i32, i32, i32, i32)) {
    let theme = HudTheme::from_names(accent, appearance);
    render_drive_scene_themed(w, h, origin_x, origin_y, dpi_scale, label, &theme)
}

#[pyfunction]
#[pyo3(name = "render_virtual_pointer_bgra", signature = (w, h, origin_x, origin_y, dpi_scale, x, y, label = "Sushi", accent = "teal", appearance = "dark"))]
#[allow(clippy::too_many_arguments)]
fn render_virtual_pointer_bgra_py(
    w: usize,
    h: usize,
    origin_x: i32,
    origin_y: i32,
    dpi_scale: f32,
    x: i32,
    y: i32,
    label: &str,
    accent: &str,
    appearance: &str,
) -> (Vec<u8>, (i32, i32, i32, i32)) {
    let spec = VirtualPointerSpec {
        x,
        y,
        label: label.to_string(),
    };
    let theme = HudTheme::from_names(accent, appearance);
    render_virtual_pointer_scene_themed(w, h, origin_x, origin_y, dpi_scale, &spec, &theme)
}

pub fn register_submodule(parent: &Bound<'_, PyModule>) -> PyResult<()> {
    let sub = PyModule::new(parent.py(), "hud_overlay")?;
    sub.add_class::<NativeHudOverlay>()?;
    sub.add("HUD_EX_STYLE", HUD_EX_STYLE)?;
    sub.add("HTTRANSPARENT", HTTRANSPARENT)?;
    sub.add("WS_EX_LAYERED", WS_EX_LAYERED)?;
    sub.add("WS_EX_TRANSPARENT", WS_EX_TRANSPARENT)?;
    sub.add("WS_EX_TOPMOST", WS_EX_TOPMOST)?;
    sub.add("WS_EX_NOACTIVATE", WS_EX_NOACTIVATE)?;
    sub.add("WS_EX_TOOLWINDOW", WS_EX_TOOLWINDOW)?;
    sub.add_function(wrap_pyfunction!(hud_ex_style_py, &sub)?)?;
    sub.add_function(wrap_pyfunction!(clamp_label_rect_py, &sub)?)?;
    sub.add_function(wrap_pyfunction!(render_guide_bgra_py, &sub)?)?;
    sub.add_function(wrap_pyfunction!(render_dry_run_bgra_py, &sub)?)?;
    sub.add_function(wrap_pyfunction!(render_drive_bgra_py, &sub)?)?;
    sub.add_function(wrap_pyfunction!(render_virtual_pointer_bgra_py, &sub)?)?;
    parent.add_submodule(&sub)?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn hud_ex_style_includes_required_click_through_flags() {
        let required =
            WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOPMOST | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW;
        assert_eq!(HUD_EX_STYLE & required, required);
        assert_eq!(HTTRANSPARENT, -1);
    }

    #[test]
    fn clamp_label_rect_keeps_callout_inside_monitor_bounds() {
        let (l, t, r, b) = clamp_label_rect(1850, 1050, 200, 32, 0, 0, 1920, 1080, 8);
        assert!(l >= 8 && t >= 8 && r <= 1912 && b <= 1072);
        let (l2, t2, r2, b2) = clamp_label_rect(-1960, -20, 180, 30, -1920, 0, 1920, 1080, 8);
        assert!(l2 >= -1912 && t2 >= 8 && r2 <= -8 && b2 <= 1072);
    }

    #[test]
    fn render_scenes_emit_nonempty_premultiplied_alpha_pixels() {
        let (g_buf, g_lbls) = render_guide_scene(
            320,
            240,
            0,
            0,
            1.0,
            &[GuideStepSpec {
                bbox: (80, 70, 160, 110),
                arrow_from: (40, 40),
                arrow_to: (120, 90),
                step_number: 1,
                label: "Click Play".to_string(),
            }],
        );
        assert_eq!(g_buf.len(), 320 * 240 * 4);
        assert!(g_buf.iter().any(|&v| v != 0));
        assert_eq!(g_lbls.len(), 1);

        let (d_buf, _) = render_dry_run_scene(
            320,
            240,
            0,
            0,
            1.0,
            &DryRunSpec {
                bbox: (90, 80, 170, 120),
                target_coords: (130, 100),
                caption: "[DRY-RUN] click #12".to_string(),
                is_red: false,
            },
        );
        assert!(d_buf.iter().any(|&v| v != 0));
    }

    #[test]
    fn render_virtual_pointer_emits_pixels_and_clamps_label() {
        let (buf, pill) = render_virtual_pointer_scene_themed(
            320,
            240,
            0,
            0,
            1.0,
            &VirtualPointerSpec {
                x: 300,
                y: 220,
                label: "Click Save".to_string(),
            },
            &HudTheme::default(),
        );
        assert_eq!(buf.len(), 320 * 240 * 4);
        assert!(buf.iter().any(|&v| v != 0));
        assert!(pill.0 >= 8 && pill.1 >= 8 && pill.2 <= 312 && pill.3 <= 232);
    }
}
