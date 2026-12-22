#![forbid(unsafe_code)]
//! Pure-Rust in-memory Set-of-Marks (SoM) compositor, PNG/JPEG encoder, XXH64 hasher, and frame diffing.
//! Zero UI side effects and zero unsafe code.

use miniz_oxide::deflate::compress_to_vec_zlib;

/// Control bounding box in target frame pixel coordinates for SoM drawing.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct SomBox {
    pub id: u32,
    pub left: i32,
    pub top: i32,
    pub right: i32,
    pub bottom: i32,
}

const PRIME64_1: u64 = 0x9E37_79B1_85EB_CA87;
const PRIME64_2: u64 = 0xC2B2_AE3D_27D4_EB4F;
const PRIME64_3: u64 = 0x1656_67B1_9E37_79F9;
const PRIME64_4: u64 = 0x85EB_CA77_C2B2_AE63;
const PRIME64_5: u64 = 0x27D4_EB2F_1656_67C5;

#[inline]
fn xxh64_round(acc: u64, input: u64) -> u64 {
    acc.wrapping_add(input.wrapping_mul(PRIME64_2))
        .rotate_left(31)
        .wrapping_mul(PRIME64_1)
}

#[inline]
fn xxh64_merge_round(acc: u64, val: u64) -> u64 {
    let val = xxh64_round(0, val);
    (acc ^ val)
        .wrapping_mul(PRIME64_1)
        .wrapping_add(PRIME64_4)
}

#[inline]
fn read_u64_le(bytes: &[u8]) -> u64 {
    u64::from_le_bytes([
        bytes[0], bytes[1], bytes[2], bytes[3], bytes[4], bytes[5], bytes[6], bytes[7],
    ])
}

#[inline]
fn read_u32_le(bytes: &[u8]) -> u32 {
    u32::from_le_bytes([bytes[0], bytes[1], bytes[2], bytes[3]])
}

/// Fast Cyan4973 64-bit XXH64 hash over arbitrary byte buffers.
pub fn compute_xxh64(data: &[u8], seed: u64) -> u64 {
    let len = data.len();
    let mut idx = 0usize;
    let mut h64 = if len >= 32 {
        let mut v1 = seed.wrapping_add(PRIME64_1).wrapping_add(PRIME64_2);
        let mut v2 = seed.wrapping_add(PRIME64_2);
        let mut v3 = seed;
        let mut v4 = seed.wrapping_sub(PRIME64_1);
        while idx + 32 <= len {
            v1 = xxh64_round(v1, read_u64_le(&data[idx..idx + 8]));
            v2 = xxh64_round(v2, read_u64_le(&data[idx + 8..idx + 16]));
            v3 = xxh64_round(v3, read_u64_le(&data[idx + 16..idx + 24]));
            v4 = xxh64_round(v4, read_u64_le(&data[idx + 24..idx + 32]));
            idx += 32;
        }
        let mut h = v1
            .rotate_left(1)
            .wrapping_add(v2.rotate_left(7))
            .wrapping_add(v3.rotate_left(12))
            .wrapping_add(v4.rotate_left(18));
        h = xxh64_merge_round(h, v1);
        h = xxh64_merge_round(h, v2);
        h = xxh64_merge_round(h, v3);
        xxh64_merge_round(h, v4)
    } else {
        seed.wrapping_add(PRIME64_5)
    };

    h64 = h64.wrapping_add(len as u64);

    while idx + 8 <= len {
        let k1 = xxh64_round(0, read_u64_le(&data[idx..idx + 8]));
        h64 ^= k1;
        h64 = h64
            .rotate_left(27)
            .wrapping_mul(PRIME64_1)
            .wrapping_add(PRIME64_4);
        idx += 8;
    }

    if idx + 4 <= len {
        let k1 = (read_u32_le(&data[idx..idx + 4]) as u64).wrapping_mul(PRIME64_1);
        h64 ^= k1;
        h64 = h64
            .rotate_left(23)
            .wrapping_mul(PRIME64_2)
            .wrapping_add(PRIME64_3);
        idx += 4;
    }

    while idx < len {
        let k1 = (data[idx] as u64).wrapping_mul(PRIME64_5);
        h64 ^= k1;
        h64 = h64.rotate_left(11).wrapping_mul(PRIME64_1);
        idx += 1;
    }

    h64 ^= h64 >> 33;
    h64 = h64.wrapping_mul(PRIME64_2);
    h64 ^= h64 >> 29;
    h64 = h64.wrapping_mul(PRIME64_3);
    h64 ^= h64 >> 32;
    h64
}

/// Percentage of pixels whose RGB Manhattan distance exceeds 3 between two equal-sized BGRA frames.
pub fn frame_diff_pct_bgra(bgra_a: &[u8], bgra_b: &[u8]) -> Result<f32, String> {
    if bgra_a.len() != bgra_b.len() {
        return Err(format!(
            "ValueError: bgra frame lengths differ ({} != {})",
            bgra_a.len(),
            bgra_b.len()
        ));
    }
    if !bgra_a.len().is_multiple_of(4) {
        return Err("ValueError: bgra buffer length must be a multiple of 4".to_string());
    }
    if bgra_a.is_empty() {
        return Ok(0.0);
    }
    let total_pixels = bgra_a.len() / 4;
    let mut changed = 0usize;
    for (pa, pb) in bgra_a
        .as_chunks::<4>()
        .0
        .iter()
        .zip(bgra_b.as_chunks::<4>().0.iter())
    {
        let delta = u16::from(pa[0].abs_diff(pb[0]))
            + u16::from(pa[1].abs_diff(pb[1]))
            + u16::from(pa[2].abs_diff(pb[2]));
        if delta > 3 {
            changed += 1;
        }
    }
    Ok(((changed as f64) * 100.0 / (total_pixels as f64)) as f32)
}

/// Extract a 1:1 native pixel RGB rectangle `[crop_x..crop_x+crop_w, crop_y..crop_y+crop_h)` from BGRA.
pub fn bgra_to_rgb_region(
    bgra: &[u8],
    src_w: usize,
    src_h: usize,
    crop_x: usize,
    crop_y: usize,
    crop_w: usize,
    crop_h: usize,
    out_rgb: &mut Vec<u8>,
) -> Result<(), String> {
    if src_w == 0 || src_h == 0 || crop_w == 0 || crop_h == 0 {
        return Err("ValueError: image and crop dimensions must be > 0".to_string());
    }
    let expected_src = src_w
        .checked_mul(src_h)
        .and_then(|v| v.checked_mul(4))
        .ok_or_else(|| "ValueError: image size overflow".to_string())?;
    if bgra.len() != expected_src {
        return Err(format!(
            "ValueError: bgra length {} does not match {}x{}x4",
            bgra.len(),
            src_w,
            src_h
        ));
    }
    let end_x = crop_x
        .checked_add(crop_w)
        .ok_or_else(|| "ValueError: crop_x overflow".to_string())?;
    let end_y = crop_y
        .checked_add(crop_h)
        .ok_or_else(|| "ValueError: crop_y overflow".to_string())?;
    if end_x > src_w || end_y > src_h {
        return Err("ValueError: crop region exceeds source frame bounds".to_string());
    }
    let out_len = crop_w
        .checked_mul(crop_h)
        .and_then(|v| v.checked_mul(3))
        .ok_or_else(|| "ValueError: output rgb size overflow".to_string())?;
    out_rgb.clear();
    out_rgb.reserve(out_len);
    for y in crop_y..end_y {
        let row_start = (y * src_w + crop_x) * 4;
        let row = &bgra[row_start..row_start + crop_w * 4];
        for px in row.as_chunks::<4>().0 {
            out_rgb.push(px[2]);
            out_rgb.push(px[1]);
            out_rgb.push(px[0]);
        }
    }
    Ok(())
}

fn push_png_chunk(out: &mut Vec<u8>, chunk_type: &[u8; 4], payload: &[u8]) {
    let len = payload.len() as u32;
    out.extend_from_slice(&len.to_be_bytes());
    out.extend_from_slice(chunk_type);
    out.extend_from_slice(payload);
    let mut hasher = crc32fast::Hasher::new();
    hasher.update(chunk_type);
    hasher.update(payload);
    out.extend_from_slice(&hasher.finalize().to_be_bytes());
}

/// Encode tightly packed 8-bit RGB buffer `(width x height x 3)` as crisp lossless PNG bytes.
pub fn encode_png_rgb(rgb: &[u8], width: usize, height: usize) -> Result<Vec<u8>, String> {
    let w32 = u32::try_from(width).map_err(|_| "ValueError: PNG width overflow".to_string())?;
    let h32 = u32::try_from(height).map_err(|_| "ValueError: PNG height overflow".to_string())?;
    if w32 == 0 || h32 == 0 {
        return Err("ValueError: PNG dimensions must be > 0".to_string());
    }
    let row_bytes = width
        .checked_mul(3)
        .ok_or_else(|| "ValueError: PNG row overflow".to_string())?;
    let expected = row_bytes
        .checked_mul(height)
        .ok_or_else(|| "ValueError: PNG buffer overflow".to_string())?;
    if rgb.len() != expected {
        return Err("ValueError: RGB buffer size mismatch for PNG encode".to_string());
    }

    let mut zlib_in = Vec::with_capacity((row_bytes + 1) * height);
    for row in rgb.chunks_exact(row_bytes) {
        // Filter type 1 (Sub): preserves lossless crisp edges while boosting deflate ratio.
        zlib_in.push(1u8);
        for (i, &b) in row.iter().enumerate() {
            let left = if i >= 3 { row[i - 3] } else { 0 };
            zlib_in.push(b.wrapping_sub(left));
        }
    }

    let idat = compress_to_vec_zlib(&zlib_in, 3);

    let mut png = Vec::with_capacity(64 + idat.len());
    png.extend_from_slice(b"\x89PNG\r\n\x1a\n");

    let mut ihdr = [0u8; 13];
    ihdr[0..4].copy_from_slice(&w32.to_be_bytes());
    ihdr[4..8].copy_from_slice(&h32.to_be_bytes());
    ihdr[8] = 8; // bit depth
    ihdr[9] = 2; // color type: Truecolor RGB
    ihdr[10] = 0; // compression method
    ihdr[11] = 0; // filter method
    ihdr[12] = 0; // interlace: none
    push_png_chunk(&mut png, b"IHDR", &ihdr);
    push_png_chunk(&mut png, b"IDAT", &idat);
    push_png_chunk(&mut png, b"IEND", &[]);
    Ok(png)
}

/// Encode tightly packed 8-bit RGB buffer as PNG or high-quality JPEG.
pub fn encode_frame_rgb(
    rgb: &[u8],
    width: usize,
    height: usize,
    image_format: &str,
    quality: u8,
) -> Result<(Vec<u8>, &'static str), String> {
    let fmt = image_format.trim().to_ascii_lowercase();
    match fmt.as_str() {
        "png" | "" => Ok((encode_png_rgb(rgb, width, height)?, "png")),
        "jpeg" | "jpg" => {
            let w16 = u16::try_from(width)
                .map_err(|_| "ValueError: JPEG width exceeds u16::MAX".to_string())?;
            let h16 = u16::try_from(height)
                .map_err(|_| "ValueError: JPEG height exceeds u16::MAX".to_string())?;
            let mut out = Vec::with_capacity(width * height / 4 + 4096);
            jpeg_encoder::Encoder::new(&mut out, quality.clamp(1, 100))
                .encode(rgb, w16, h16, jpeg_encoder::ColorType::Rgb)
                .map_err(|e| format!("JPEG encode failed: {e}"))?;
            Ok((out, "jpeg"))
        }
        other => Err(format!(
            "ValueError: unsupported image_format '{other}' (expected 'png' or 'jpeg')"
        )),
    }
}

const SOM_PALETTE: [[u8; 3]; 5] = [
    [225, 55, 45],   // Vermilion
    [13, 148, 136],  // Teal
    [217, 119, 6],   // Amber
    [37, 99, 235],   // Royal blue
    [5, 150, 105],   // Emerald
];

const GLYPH_WIDTH: i32 = 5;
const GLYPH_HEIGHT: i32 = 7;

fn glyph_bits(ch: char) -> Option<[u8; 7]> {
    match ch {
        '0' => Some([0b01110, 0b10001, 0b10011, 0b10101, 0b11001, 0b10001, 0b01110]),
        '1' => Some([0b00100, 0b01100, 0b00100, 0b00100, 0b00100, 0b00100, 0b01110]),
        '2' => Some([0b01110, 0b10001, 0b00001, 0b00110, 0b01000, 0b10000, 0b11111]),
        '3' => Some([0b11110, 0b00001, 0b00001, 0b01110, 0b00001, 0b00001, 0b11110]),
        '4' => Some([0b00010, 0b00110, 0b01010, 0b10010, 0b11111, 0b00010, 0b00010]),
        '5' => Some([0b11111, 0b10000, 0b10000, 0b11110, 0b00001, 0b00001, 0b11110]),
        '6' => Some([0b01110, 0b10000, 0b10000, 0b11110, 0b10001, 0b10001, 0b01110]),
        '7' => Some([0b11111, 0b00001, 0b00010, 0b00100, 0b01000, 0b01000, 0b01000]),
        '8' => Some([0b01110, 0b10001, 0b10001, 0b01110, 0b10001, 0b10001, 0b01110]),
        '9' => Some([0b01110, 0b10001, 0b10001, 0b01111, 0b00001, 0b00001, 0b01110]),
        '[' => Some([0b01110, 0b01000, 0b01000, 0b01000, 0b01000, 0b01000, 0b01110]),
        ']' => Some([0b01110, 0b00010, 0b00010, 0b00010, 0b00010, 0b00010, 0b01110]),
        _ => None,
    }
}

#[inline]
fn set_pixel_rgb(rgb: &mut [u8], w: usize, h: usize, x: i32, y: i32, color: [u8; 3]) {
    if x < 0 || y < 0 || x >= w as i32 || y >= h as i32 {
        return;
    }
    let idx = (y as usize * w + x as usize) * 3;
    rgb[idx] = color[0];
    rgb[idx + 1] = color[1];
    rgb[idx + 2] = color[2];
}

fn fill_rect_rgb(
    rgb: &mut [u8],
    w: usize,
    h: usize,
    left: i32,
    top: i32,
    right: i32,
    bottom: i32,
    color: [u8; 3],
) {
    let x0 = left.max(0).min(w as i32);
    let y0 = top.max(0).min(h as i32);
    let x1 = right.max(0).min(w as i32);
    let y1 = bottom.max(0).min(h as i32);
    for y in y0..y1 {
        let row_start = (y as usize * w + x0 as usize) * 3;
        for x in 0..(x1 - x0) as usize {
            let p = row_start + x * 3;
            rgb[p] = color[0];
            rgb[p + 1] = color[1];
            rgb[p + 2] = color[2];
        }
    }
}

fn draw_box_outline(
    rgb: &mut [u8],
    w: usize,
    h: usize,
    b: SomBox,
    thickness: i32,
    color: [u8; 3],
) {
    let x0 = b.left.max(0).min(w as i32 - 1);
    let y0 = b.top.max(0).min(h as i32 - 1);
    let x1 = b.right.max(x0 + 1).min(w as i32);
    let y1 = b.bottom.max(y0 + 1).min(h as i32);
    let t = thickness.max(1).min((x1 - x0).min(y1 - y0));

    fill_rect_rgb(rgb, w, h, x0, y0, x1, y0 + t, color);
    fill_rect_rgb(rgb, w, h, x0, y1 - t, x1, y1, color);
    fill_rect_rgb(rgb, w, h, x0, y0, x0 + t, y1, color);
    fill_rect_rgb(rgb, w, h, x1 - t, y0, x1, y1, color);
}

#[inline]
fn rects_intersect(a: (i32, i32, i32, i32), b: (i32, i32, i32, i32)) -> bool {
    a.0 < b.2 && a.2 > b.0 && a.1 < b.3 && a.3 > b.1
}

fn fits_without_overlap(
    cand: (i32, i32, i32, i32),
    frame_w: i32,
    frame_h: i32,
    placed: &[(u32, i32, i32, i32, i32)],
) -> bool {
    if cand.0 < 0 || cand.1 < 0 || cand.2 > frame_w || cand.3 > frame_h {
        return false;
    }
    !placed
        .iter()
        .any(|&(_, pl, pt, pr, pb)| rects_intersect(cand, (pl, pt, pr, pb)))
}

fn choose_badge_rect(
    b: SomBox,
    bw: i32,
    bh: i32,
    frame_w: i32,
    frame_h: i32,
    placed: &[(u32, i32, i32, i32, i32)],
) -> (i32, i32, i32, i32) {
    let anchors = [
        (b.left, b.top - bh - 1),
        (b.left + 1, b.top + 1),
        (b.left, b.bottom + 1),
        (b.right + 1, b.top),
        (b.left - bw - 1, b.top),
        (b.right - bw, b.top - bh - 1),
        (b.right - bw - 1, b.bottom - bh - 1),
    ];
    for (ax, ay) in anchors {
        let cand = (ax, ay, ax + bw, ay + bh);
        if fits_without_overlap(cand, frame_w, frame_h, placed) {
            return cand;
        }
    }

    let max_x = (frame_w - bw).max(0);
    let max_y = (frame_h - bh).max(0);
    let step_x = (bw + 2).max(4);
    let step_y = (bh + 2).max(4);
    for ring in 1i32..=10 {
        for ry in -ring..=ring {
            for rx in -ring..=ring {
                if rx.abs() != ring && ry.abs() != ring {
                    continue;
                }
                let cx = (b.left + rx * step_x).clamp(0, max_x);
                let cy = (b.top + ry * step_y).clamp(0, max_y);
                let cand = (cx, cy, cx + bw, cy + bh);
                if fits_without_overlap(cand, frame_w, frame_h, placed) {
                    return cand;
                }
            }
        }
    }

    let fx = b.left.clamp(0, max_x);
    let fy = b.top.clamp(0, max_y);
    (fx, fy, (fx + bw).min(frame_w), (fy + bh).min(frame_h))
}

fn draw_badge(
    rgb: &mut [u8],
    w: usize,
    h: usize,
    rect: (i32, i32, i32, i32),
    label: &str,
    bg_color: [u8; 3],
) {
    let (l, t, r, b) = rect;
    fill_rect_rgb(rgb, w, h, l, t, r, b, [15, 15, 18]);
    fill_rect_rgb(rgb, w, h, l + 1, t + 1, r - 1, b - 1, bg_color);

    let mut cur_x = l + 2;
    let base_y = t + 2;
    for ch in label.chars() {
        if let Some(rows) = glyph_bits(ch) {
            for (dy, bits) in rows.iter().enumerate() {
                for dx in 0..GLYPH_WIDTH {
                    let mask = 1u8 << (GLYPH_WIDTH - 1 - dx);
                    if (bits & mask) != 0 {
                        set_pixel_rgb(
                            rgb,
                            w,
                            h,
                            cur_x + dx,
                            base_y + dy as i32,
                            [255, 255, 255],
                        );
                    }
                }
            }
        }
        cur_x += GLYPH_WIDTH + 1;
    }
}

/// Composite crisp bounding boxes and collision-aware `[id]` badges onto an RGB buffer in memory.
pub fn draw_som_overlay(
    rgb: &mut [u8],
    width: usize,
    height: usize,
    boxes: &[SomBox],
) -> Vec<(u32, i32, i32, i32, i32)> {
    if width < 8 || height < 8 || boxes.is_empty() || rgb.len() != width * height * 3 {
        return Vec::new();
    }
    let fw = width as i32;
    let fh = height as i32;
    let stroke = if width >= 640 && height >= 360 { 2 } else { 1 };

    let mut valid_boxes = Vec::with_capacity(boxes.len());
    for &b in boxes {
        let clamped = SomBox {
            id: b.id,
            left: b.left.clamp(0, fw - 1),
            top: b.top.clamp(0, fh - 1),
            right: b.right.clamp(0, fw),
            bottom: b.bottom.clamp(0, fh),
        };
        if clamped.right - clamped.left < 2 || clamped.bottom - clamped.top < 2 {
            continue;
        }
        let color = SOM_PALETTE[(clamped.id as usize) % SOM_PALETTE.len()];
        draw_box_outline(rgb, width, height, clamped, stroke, color);
        valid_boxes.push(clamped);
    }

    let mut placed_badges = Vec::with_capacity(valid_boxes.len());
    for b in valid_boxes {
        let label = format!("[{}]", b.id);
        let glyphs = label.chars().count() as i32;
        let bw = (glyphs * GLYPH_WIDTH + (glyphs - 1).max(0) + 4).min(fw);
        let bh = (GLYPH_HEIGHT + 4).min(fh);
        let color = SOM_PALETTE[(b.id as usize) % SOM_PALETTE.len()];
        let rect = choose_badge_rect(b, bw, bh, fw, fh, &placed_badges);
        draw_badge(rgb, width, height, rect, &label, color);
        placed_badges.push((b.id, rect.0, rect.1, rect.2, rect.3));
    }

    placed_badges
}

/// Compute collision-free `[id]` badge rectangles without mutating any image buffer.
pub fn compute_som_badge_rects(
    width: usize,
    height: usize,
    boxes: &[SomBox],
) -> Vec<(u32, i32, i32, i32, i32)> {
    if width < 8 || height < 8 || boxes.is_empty() {
        return Vec::new();
    }
    let fw = width as i32;
    let fh = height as i32;
    let mut placed_badges = Vec::with_capacity(boxes.len());
    for &b in boxes {
        let clamped = SomBox {
            id: b.id,
            left: b.left.clamp(0, fw - 1),
            top: b.top.clamp(0, fh - 1),
            right: b.right.clamp(0, fw),
            bottom: b.bottom.clamp(0, fh),
        };
        if clamped.right - clamped.left < 2 || clamped.bottom - clamped.top < 2 {
            continue;
        }
        let label = format!("[{}]", clamped.id);
        let glyphs = label.chars().count() as i32;
        let bw = (glyphs * GLYPH_WIDTH + (glyphs - 1).max(0) + 4).min(fw);
        let bh = (GLYPH_HEIGHT + 4).min(fh);
        let rect = choose_badge_rect(clamped, bw, bh, fw, fh, &placed_badges);
        placed_badges.push((clamped.id, rect.0, rect.1, rect.2, rect.3));
    }
    placed_badges
}

#[cfg(feature = "python-module")]
#[pyo3::pyfunction]
#[pyo3(name = "compute_badge_rects", signature = (width, height, boxes))]
fn compute_badge_rects_py(
    width: usize,
    height: usize,
    boxes: Vec<(u32, i32, i32, i32, i32)>,
) -> Vec<(u32, i32, i32, i32, i32)> {
    let specs: Vec<SomBox> = boxes
        .into_iter()
        .map(|(id, left, top, right, bottom)| SomBox {
            id,
            left,
            top,
            right,
            bottom,
        })
        .collect();
    compute_som_badge_rects(width, height, &specs)
}

#[cfg(feature = "python-module")]
pub fn register_submodule(parent: &pyo3::Bound<'_, pyo3::types::PyModule>) -> pyo3::PyResult<()> {
    use pyo3::prelude::*;

    let sub = PyModule::new(parent.py(), "som_compositor")?;
    sub.add_function(wrap_pyfunction!(compute_badge_rects_py, &sub)?)?;
    parent.add_submodule(&sub)?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn xxh64_matches_reference_vectors() {
        assert_eq!(compute_xxh64(b"", 0), 0xEF46_DB37_51D8_E999);
        assert_eq!(
            compute_xxh64(b"sushi-stage14", 0),
            compute_xxh64(b"sushi-stage14", 0)
        );
        assert_ne!(
            compute_xxh64(b"sushi-stage14-a", 0),
            compute_xxh64(b"sushi-stage14-b", 0)
        );
    }

    #[test]
    fn frame_diff_computes_exact_percentage() {
        let a = [20u8, 20, 20, 255].repeat(20);
        let mut b = a.clone();
        assert_eq!(frame_diff_pct_bgra(&a, &b).unwrap(), 0.0);
        for i in 0..5 {
            b[i * 4] = 220;
        }
        let pct = frame_diff_pct_bgra(&a, &b).unwrap();
        assert!((pct - 25.0).abs() < 0.01);
    }

    #[test]
    fn png_encoder_emits_valid_signature_and_ihdr() {
        let rgb = [10u8, 20, 30].repeat(16 * 12);
        let png = encode_png_rgb(&rgb, 16, 12).unwrap();
        assert!(png.starts_with(b"\x89PNG\r\n\x1a\n"));
        assert_eq!(&png[12..16], b"IHDR");
        assert_eq!(u32::from_be_bytes([png[16], png[17], png[18], png[19]]), 16);
        assert_eq!(u32::from_be_bytes([png[20], png[21], png[22], png[23]]), 12);
        assert!(png.ends_with(b"IEND\xAE\x42\x60\x82"));
    }

    #[test]
    fn som_collision_avoidance_separates_adjacent_small_buttons() {
        let w = 400;
        let h = 240;
        let mut rgb = vec![30u8; w * h * 3];
        let boxes = vec![
            SomBox {
                id: 1,
                left: 100,
                top: 100,
                right: 120,
                bottom: 120,
            },
            SomBox {
                id: 2,
                left: 122,
                top: 100,
                right: 142,
                bottom: 120,
            },
            SomBox {
                id: 3,
                left: 144,
                top: 100,
                right: 164,
                bottom: 120,
            },
            SomBox {
                id: 4,
                left: 166,
                top: 100,
                right: 186,
                bottom: 120,
            },
        ];
        let placed = draw_som_overlay(&mut rgb, w, h, &boxes);
        assert_eq!(placed.len(), 4);
        for (i, item_a) in placed.iter().enumerate() {
            let a = (item_a.1, item_a.2, item_a.3, item_a.4);
            for item_b in placed.iter().skip(i + 1) {
                let b = (item_b.1, item_b.2, item_b.3, item_b.4);
                assert!(!rects_intersect(a, b));
            }
        }
    }

    #[test]
    fn compute_som_badge_rects_matches_non_overlapping_layout() {
        let boxes = vec![
            SomBox {
                id: 1,
                left: 50,
                top: 50,
                right: 90,
                bottom: 80,
            },
            SomBox {
                id: 2,
                left: 55,
                top: 52,
                right: 95,
                bottom: 82,
            },
        ];
        let rects = compute_som_badge_rects(320, 240, &boxes);
        assert_eq!(rects.len(), 2);
        let a = (rects[0].1, rects[0].2, rects[0].3, rects[0].4);
        let b = (rects[1].1, rects[1].2, rects[1].3, rects[1].4);
        assert!(!rects_intersect(a, b));
    }
}
