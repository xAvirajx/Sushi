//! The Rust port of `src/sushi/native_core.py`.

#![forbid(unsafe_code)]

use aho_corasick::AhoCorasick;

const LLKHF_INJECTED: i64 = 0x10;
const LLKHF_LOWER_IL_INJECTED: i64 = 0x02;
const LLMHF_INJECTED: i64 = 0x01;
const LLMHF_LOWER_IL_INJECTED: i64 = 0x02;

const VK_ESCAPE: i64 = 0x1B;
const WM_KEYDOWN: i64 = 0x0100;
const WM_SYSKEYDOWN: i64 = 0x0104;
const WM_MOUSEMOVE: i64 = 0x0200;

fn is_physical_mouse_button_msg(wparam: i64) -> bool {
    matches!(wparam, 0x0201 | 0x0204 | 0x0207 | 0x020A | 0x020B)
}

/// Port of `is_injected_keyboard_flags` (`src/sushi/native_core.py:21`).
pub fn is_injected_keyboard_flags(flags: i64) -> Result<bool, String> {
    Ok((flags & (LLKHF_INJECTED | LLKHF_LOWER_IL_INJECTED)) != 0)
}

/// Port of `is_injected_mouse_flags` (`src/sushi/native_core.py:26`).
pub fn is_injected_mouse_flags(flags: i64) -> Result<bool, String> {
    Ok((flags & (LLMHF_INJECTED | LLMHF_LOWER_IL_INJECTED)) != 0)
}

/// Port of `classify_ll_keyboard_event` (`src/sushi/native_core.py:31`).
pub fn classify_ll_keyboard_event(
    vk_code: i64,
    flags: i64,
    wparam: i64,
    monitoring_active: bool,
    already_triggered: bool,
) -> Result<Option<String>, String> {
    if (flags & (LLKHF_INJECTED | LLKHF_LOWER_IL_INJECTED)) != 0 {
        return Ok(None);
    }
    if wparam != WM_KEYDOWN && wparam != WM_SYSKEYDOWN {
        return Ok(None);
    }
    if !monitoring_active || already_triggered {
        return Ok(None);
    }
    if vk_code == VK_ESCAPE {
        Ok(Some("escape_key".to_string()))
    } else {
        Ok(Some("keyboard_input".to_string()))
    }
}

/// Port of `classify_ll_mouse_event` (`src/sushi/native_core.py:48`).
pub fn classify_ll_mouse_event(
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
    if (flags & (LLMHF_INJECTED | LLMHF_LOWER_IL_INJECTED)) != 0 {
        return Ok(vec![1.0, 0.0, 0.0]);
    }
    if !monitoring_active || already_triggered {
        return Ok(vec![0.0, 0.0, 0.0]);
    }
    let dx = (x as f64) - (expected_x as f64);
    let dy = (y as f64) - (expected_y as f64);
    let delta_px = dx.hypot(dy);
    if wparam == WM_MOUSEMOVE {
        if delta_px <= deadzone_px {
            return Ok(vec![0.0, 0.0, delta_px]);
        }
        return Ok(vec![0.0, 1.0, delta_px]);
    }
    if is_physical_mouse_button_msg(wparam) {
        return Ok(vec![0.0, 1.0, delta_px]);
    }
    Ok(vec![0.0, 0.0, 0.0])
}

#[inline]
pub(crate) fn round_clamp_i16(val: f64) -> i16 {
    let r = val.round_ties_even();
    if r <= -32768.0 {
        -32768
    } else if r >= 32767.0 {
        32767
    } else {
        r as i16
    }
}

pub(crate) fn resample_mono_slice(
    mono: &[f64],
    src_rate: i64,
    dst_rate: i64,
    out_count: usize,
) -> Vec<u8> {
    if out_count == 0 {
        return Vec::new();
    }
    if mono.is_empty() {
        return vec![0u8; out_count * 2];
    }
    let mut out = Vec::with_capacity(out_count * 2);
    if src_rate == dst_rate && mono.len() == out_count {
        for &v in mono {
            out.extend_from_slice(&round_clamp_i16(v).to_le_bytes());
        }
        return out;
    }
    if mono.len() == 1 || out_count == 1 {
        let bytes = round_clamp_i16(mono[0]).to_le_bytes();
        for _ in 0..out_count {
            out.extend_from_slice(&bytes);
        }
        return out;
    }
    let n_in = mono.len();
    let step = ((n_in - 1) as f64) / ((out_count - 1) as f64);
    for i in 0..out_count {
        let pos = (i as f64) * step;
        let lo = pos.floor() as usize;
        let hi = (lo + 1).min(n_in - 1);
        let frac = pos - (lo as f64);
        let interp = mono[lo] * (1.0 - frac) + mono[hi] * frac;
        out.extend_from_slice(&round_clamp_i16(interp).to_le_bytes());
    }
    out
}

pub(crate) fn resample_mono_i16_slice(
    flat: &[i16],
    channels: usize,
    src_rate: i64,
    dst_rate: i64,
    out_len: i64,
) -> Result<Vec<u8>, String> {
    if out_len <= 0 {
        return Ok(Vec::new());
    }
    if out_len > 1_000_000 {
        return Err(format!(
            "ValueError: out_len exceeds maximum 1_000_000 (got {out_len})"
        ));
    }
    let out_count = out_len as usize;
    let ch = channels.clamp(1, 64);
    let frame_count = flat.len() / ch;
    if frame_count == 0 {
        return Ok(vec![0u8; out_count * 2]);
    }
    let mut mono = Vec::with_capacity(frame_count);
    for frame in flat.chunks_exact(ch) {
        if ch > 1 {
            let sum: i64 = frame.iter().map(|&v| i64::from(v)).sum();
            mono.push(f64::from(round_clamp_i16((sum as f64) / (ch as f64))));
        } else {
            mono.push(f64::from(frame[0]));
        }
    }
    Ok(resample_mono_slice(&mono, src_rate, dst_rate, out_count))
}

/// Port of `resample_mono_i16_bytes` (`src/sushi/native_core.py:77`).
pub fn resample_mono_i16_bytes(
    pcm_bytes: Vec<u8>,
    channels: i64,
    src_rate: i64,
    dst_rate: i64,
    out_len: i64,
) -> Result<Vec<u8>, String> {
    let ch = channels.clamp(1, 64) as usize;
    let (chunks, _) = pcm_bytes.as_chunks::<2>();
    let flat: Vec<i16> = chunks.iter().map(|&c| i16::from_le_bytes(c)).collect();
    resample_mono_i16_slice(&flat, ch, src_rate, dst_rate, out_len)
}

/// Port of `scan_honeytokens_plain` (`src/sushi/native_core.py:126`).
pub fn scan_honeytokens_plain(tokens: Vec<String>, text: String) -> Result<Vec<i64>, String> {
    if text.is_empty() || tokens.is_empty() {
        return Ok(Vec::new());
    }
    let non_empty: Vec<(usize, &str)> = tokens
        .iter()
        .enumerate()
        .filter(|(_, t)| !t.is_empty())
        .map(|(i, t)| (i, t.as_str()))
        .collect();
    if non_empty.is_empty() {
        return Ok(Vec::new());
    }
    let patterns: Vec<&str> = non_empty.iter().map(|(_, s)| *s).collect();
    let ac = AhoCorasick::new(&patterns)
        .map_err(|e| format!("RuntimeError: failed to build Aho-Corasick automaton: {e}"))?;
    let mut matched = vec![false; non_empty.len()];
    for m in ac.find_overlapping_iter(&text) {
        matched[m.pattern().as_usize()] = true;
    }
    let mut hits = Vec::new();
    for (pat_idx, (orig_idx, _)) in non_empty.iter().enumerate() {
        if matched[pat_idx] {
            hits.push(*orig_idx as i64);
        }
    }
    Ok(hits)
}

/// Port of `compute_block_stats_i16_bytes` (`src/sushi/native_core.py:148`).
pub fn compute_block_stats_i16_bytes(pcm_bytes: Vec<u8>) -> Result<Vec<f64>, String> {
    let (chunks, _) = pcm_bytes.as_chunks::<2>();
    if chunks.is_empty() {
        return Ok(vec![0.0, 0.0]);
    }
    let n = chunks.len();
    let mut peak = 0.0_f64;
    let mut sq_sum = 0.0_f64;
    for &chunk in chunks {
        let s = i16::from_le_bytes(chunk);
        let f = f64::from(s) / 32768.0;
        let af = f.abs();
        if af > peak {
            peak = af;
        }
        sq_sum += f * f;
    }
    Ok(vec![(sq_sum / (n as f64)).sqrt(), peak])
}

/// Port of `double_clap_detect_i16_bytes` (`src/sushi/native_core.py`).
pub fn double_clap_detect_i16_bytes(
    pcm_bytes: Vec<u8>,
    sample_rate: i64,
    peak_min: f64,
    rms_ratio: f64,
    max_duration_ms: f64,
    min_gap_ms: f64,
    max_gap_ms: f64,
    cooldown_s: f64,
) -> Result<Vec<Vec<f64>>, String> {
    crate::audio_dsp::detect_double_clap_i16_bytes(
        &pcm_bytes,
        sample_rate,
        peak_min,
        rms_ratio,
        max_duration_ms,
        min_gap_ms,
        max_gap_ms,
        cooldown_s,
    )
}
