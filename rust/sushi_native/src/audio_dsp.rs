//! Native Rust 16 kHz Double-Clap DSP, FFT broadband validator, and frame resampler.

use std::collections::VecDeque;
use std::f64::consts::PI;

use pyo3::buffer::{Element, PyBuffer};
use pyo3::prelude::*;
use pyo3::types::{PyByteArray, PyBytes};
use rustfft::FftPlanner;
use rustfft::num_complex::Complex;

fn push_i16_bytes_f32(raw: &[u8], out: &mut Vec<f32>) {
    let (chunks, _) = raw.as_chunks::<2>();
    out.reserve(chunks.len());
    for &ch in chunks {
        out.push((i16::from_le_bytes(ch) as f32) / 32768.0);
    }
}

fn read_pybuf<T: Element + Copy>(
    py: Python<'_>,
    obj: &Bound<'_, PyAny>,
    out: &mut Vec<f32>,
    conv: impl Fn(T) -> f32,
) -> Option<PyResult<()>> {
    let buf = PyBuffer::<T>::get(obj).ok()?;
    Some(buf.to_vec(py).map(|vec| {
        out.reserve(vec.len());
        out.extend(vec.into_iter().map(conv));
    }))
}

fn extract_f32_samples(py: Python<'_>, obj: &Bound<'_, PyAny>, out: &mut Vec<f32>) -> PyResult<()> {
    out.clear();
    if let Ok(b) = obj.cast::<PyBytes>() {
        push_i16_bytes_f32(b.as_bytes(), out);
        return Ok(());
    }
    if let Ok(ba) = obj.cast::<PyByteArray>() {
        // SAFETY: Reading bytes synchronously while holding the GIL without re-entering Python.
        push_i16_bytes_f32(unsafe { ba.as_bytes() }, out);
        return Ok(());
    }
    if let Some(res) = read_pybuf::<i16>(py, obj, out, |s| (s as f32) / 32768.0) {
        return res;
    }
    if let Some(res) = read_pybuf::<f32>(py, obj, out, |v| v) {
        return res;
    }
    if let Some(res) = read_pybuf::<f64>(py, obj, out, |v| v as f32) {
        return res;
    }
    if let Ok(buf) = PyBuffer::<u8>::get(obj) {
        let vec = buf.to_vec(py)?;
        push_i16_bytes_f32(&vec, out);
        return Ok(());
    }
    Err(pyo3::exceptions::PyTypeError::new_err(
        "Expected bytes, bytearray, or int16/float32/float64 buffer",
    ))
}

#[derive(Default)]
struct DetectorState {
    total_samples: usize,
    noise_rms: VecDeque<f64>,
    in_impulse: bool,
    imp_start_sample: usize,
    imp_last_sample: usize,
    imp_peak: f64,
    imp_rms: f64,
    imp_noise_floor: f64,
    imp_wave: Vec<f32>,
    imp_too_long: bool,
    pending_clap: Option<(f64, f64)>,
    last_trigger_s: Option<f64>,
    chatter_suppress_until_s: Option<f64>,
    last_candidate_accepted: bool,
    last_rejection_reason: Option<String>,
}

impl DetectorState {
    fn reset_new() -> Self {
        Self {
            noise_rms: VecDeque::with_capacity(25),
            imp_noise_floor: 1e-4,
            ..Self::default()
        }
    }
}

#[pyclass(name = "NativeDoubleClapDetector")]
pub struct NativeDoubleClapDetector {
    sample_rate: usize,
    peak_min: f64,
    rms_ratio: f64,
    max_duration_ms: f64,
    min_gap_ms: f64,
    max_gap_ms: f64,
    cooldown_s: f64,
    st: DetectorState,
    scratch_block: Vec<f32>,
    scratch_pcm: Vec<f32>,
    fft_planner: FftPlanner<f64>,
    fft_buf: Vec<Complex<f64>>,
}

pub type WakeTuple = (f64, f64, f64, f64);
pub type BlockTelemetryTuple = (f64, f64, f64, f64, bool, Option<WakeTuple>, Option<String>);

impl NativeDoubleClapDetector {
    fn median_noise_floor(&self) -> f64 {
        if self.st.noise_rms.is_empty() {
            return 1e-4;
        }
        let mut sorted: Vec<f64> = self.st.noise_rms.iter().copied().collect();
        sorted.sort_by(f64::total_cmp);
        let n = sorted.len();
        let med = if n % 2 == 1 {
            sorted[n / 2]
        } else {
            0.5 * (sorted[n / 2 - 1] + sorted[n / 2])
        };
        med.max(1e-4)
    }

    fn push_noise_rms(&mut self, rms: f64) {
        if self.st.noise_rms.len() >= 25 {
            self.st.noise_rms.pop_front();
        }
        self.st.noise_rms.push_back(rms);
    }

    fn is_broadband_impulse(&mut self, lo_in: Option<usize>, hi_in: Option<usize>) -> bool {
        let wave_len = self.st.imp_wave.len();
        if wave_len == 0 {
            return false;
        }
        let (mut lo, mut hi) = match (lo_in, hi_in) {
            (Some(a), Some(b)) => (a, b + 1),
            _ => {
                let pk = self
                    .st
                    .imp_wave
                    .iter()
                    .enumerate()
                    .max_by(|(_, a), (_, b)| a.abs().total_cmp(&b.abs()))
                    .map_or(0, |(i, _)| i);
                (pk, pk + 1)
            }
        };

        let min_win = 256usize.min(wave_len);
        if hi.saturating_sub(lo) < min_win {
            let mid = (lo + hi) / 2;
            lo = mid.saturating_sub(min_win / 2);
            hi = wave_len.min(lo + min_win);
            lo = hi.saturating_sub(min_win);
        }

        let core_wave = &self.st.imp_wave[lo..hi];
        let core_len = core_wave.len();
        let n_fft = 256usize.max(core_len);

        self.fft_buf.clear();
        self.fft_buf.resize(n_fft, Complex::new(0.0, 0.0));
        if core_len >= 8 {
            let mean = core_wave.iter().map(|&v| f64::from(v)).sum::<f64>() / (core_len as f64);
            let denom = (core_len - 1) as f64;
            for (k, &v) in core_wave.iter().enumerate() {
                let hann = 0.5 * (1.0 - (2.0 * PI * (k as f64) / denom).cos());
                self.fft_buf[k].re = (f64::from(v) - mean) * hann;
            }
        } else {
            for (k, &v) in core_wave.iter().enumerate() {
                self.fft_buf[k].re = f64::from(v);
            }
        }

        self.fft_planner
            .plan_fft_forward(n_fft)
            .process(&mut self.fft_buf);

        let sr = self.sample_rate as f64;
        let hi_hz = 7500.0_f64.min(0.46 * sr);
        let lo_hz = 200.0_f64.min(0.1 * hi_hz);
        let rfft_bins = (n_fft / 2) + 1;

        let mut band: Vec<f64> = Vec::with_capacity(rfft_bins);
        let mut total = 0.0_f64;
        for (k, c) in self.fft_buf.iter().enumerate().take(rfft_bins) {
            let freq = (k as f64) * sr / (n_fft as f64);
            if freq >= lo_hz && freq <= hi_hz {
                let pwr = c.norm_sqr();
                total += pwr;
                band.push(pwr);
            }
        }
        if band.len() < 4 {
            return true;
        }
        if total <= 1e-18 {
            return false;
        }

        let band_len = band.len() as f64;
        let sum_pos: f64 = band.iter().map(|&b| b + 1e-18).sum();
        let sum_log: f64 = band.iter().map(|&b| (b + 1e-18).ln()).sum();
        let sfm = (sum_log / band_len).exp() / (sum_pos / band_len);
        let entropy_sum: f64 = band
            .iter()
            .map(|&b| {
                let p = (b + 1e-18) / sum_pos;
                -p * p.ln()
            })
            .sum();
        let spectral_entropy = entropy_sum / band_len.ln();

        band.sort_by(f64::total_cmp);
        let top3_share = band.iter().rev().take(3).sum::<f64>() / total;
        sfm >= 0.02 && spectral_entropy >= 0.55 && top3_share <= 0.42
    }

    fn imp_span_ms(&self) -> f64 {
        ((self
            .st
            .imp_last_sample
            .saturating_sub(self.st.imp_start_sample)) as f64)
            / (self.sample_rate as f64)
            * 1000.0
    }

    fn reject_impulse(&mut self, reason: &str) -> Option<WakeTuple> {
        self.st.imp_wave.clear();
        self.st.last_rejection_reason = Some(reason.to_string());
        None
    }

    fn finalize_impulse_internal(&mut self) -> Option<WakeTuple> {
        self.st.last_candidate_accepted = false;
        self.st.last_rejection_reason = None;
        if !self.st.in_impulse {
            return None;
        }
        self.st.in_impulse = false;

        let imp_snr = self.st.imp_peak / self.st.imp_noise_floor.max(1e-4);
        if self.st.imp_peak < self.peak_min || imp_snr < self.rms_ratio {
            return self.reject_impulse("low_peak");
        }

        let sr = self.sample_rate as f64;
        let mut duration_ms = self.imp_span_ms();

        let (mut core_first, mut core_last) = (None, None);
        let has_wave = !self.st.imp_too_long && !self.st.imp_wave.is_empty();
        if has_wave {
            let core_thresh = 0.02_f64
                .max(0.50 * self.st.imp_peak)
                .max(3.0 * self.st.imp_noise_floor);
            core_first = self
                .st
                .imp_wave
                .iter()
                .position(|&v| f64::from(v.abs()) >= core_thresh);
            core_last = self
                .st
                .imp_wave
                .iter()
                .rposition(|&v| f64::from(v.abs()) >= core_thresh);
            if let (Some(a), Some(b)) = (core_first, core_last) {
                duration_ms = ((b - a) as f64) / sr * 1000.0;
            }
        }

        if self.st.imp_too_long || duration_ms > self.max_duration_ms {
            return self.reject_impulse("too_long");
        }
        if has_wave && !self.is_broadband_impulse(core_first, core_last) {
            return self.reject_impulse("non_broadband");
        }
        self.st.imp_wave.clear();

        let clap_s = (self.st.imp_start_sample as f64) / sr;
        if let Some(last_t) = self.st.last_trigger_s
            && (clap_s - last_t) < self.cooldown_s
        {
            return None;
        }
        if let Some(suppress_until) = self.st.chatter_suppress_until_s
            && clap_s < suppress_until
        {
            self.st.chatter_suppress_until_s = Some(clap_s + (self.min_gap_ms / 1000.0));
            self.st.pending_clap = None;
            return None;
        }

        self.st.last_candidate_accepted = true;
        let Some((prev_s, prev_peak)) = self.st.pending_clap else {
            self.st.pending_clap = Some((clap_s, self.st.imp_peak));
            return None;
        };

        let gap_ms = (clap_s - prev_s) * 1000.0;
        if gap_ms < self.min_gap_ms {
            self.st.pending_clap = None;
            self.st.chatter_suppress_until_s = Some(clap_s + (self.min_gap_ms / 1000.0));
            self.st.last_candidate_accepted = false;
            return None;
        }
        if gap_ms <= self.max_gap_ms {
            self.st.pending_clap = None;
            self.st.last_trigger_s = Some(clap_s);
            return Some((clap_s, prev_peak, self.st.imp_peak, gap_ms));
        }

        self.st.pending_clap = Some((clap_s, self.st.imp_peak));
        None
    }

    fn process_slice(&mut self, samples: &[f32]) -> BlockTelemetryTuple {
        self.st.last_candidate_accepted = false;
        self.st.last_rejection_reason = None;
        if samples.is_empty() {
            return (0.0, 0.0, 1e-4, 0.0, false, None, None);
        }

        let block_start = self.st.total_samples;
        self.st.total_samples += samples.len();

        let mut block_peak = 0.0_f64;
        let mut sq_sum = 0.0_f64;
        for &s in samples {
            let sf = f64::from(s);
            block_peak = block_peak.max(sf.abs());
            sq_sum += sf * sf;
        }
        let block_rms = (sq_sum / (samples.len() as f64)).sqrt();
        let noise_floor = self.median_noise_floor();
        let snr_ratio = block_peak / noise_floor;
        let tail_cap_ms = 450.0_f64.max(self.max_duration_ms * 3.0);

        if !self.st.in_impulse {
            let entry_thresh = 0.02_f64.max(0.25 * block_peak);
            if block_peak >= self.peak_min && snr_ratio >= self.rms_ratio {
                let first_idx = samples
                    .iter()
                    .position(|&s| f64::from(s.abs()) >= entry_thresh)
                    .unwrap_or(0);
                let last_idx = samples
                    .iter()
                    .rposition(|&s| f64::from(s.abs()) >= entry_thresh)
                    .unwrap_or(samples.len() - 1);
                self.st.in_impulse = true;
                self.st.imp_start_sample = block_start + first_idx;
                self.st.imp_last_sample = block_start + last_idx;
                self.st.imp_peak = block_peak;
                self.st.imp_rms = block_rms;
                self.st.imp_noise_floor = noise_floor;
                self.st.imp_too_long = self.imp_span_ms() > tail_cap_ms;
                self.st.imp_wave.clear();
                if !self.st.imp_too_long {
                    self.st.imp_wave.extend_from_slice(samples);
                }
            } else {
                self.push_noise_rms(block_rms);
            }
            return (
                block_rms,
                block_peak,
                noise_floor,
                snr_ratio,
                false,
                None,
                None,
            );
        }

        let tail_thresh = 0.02_f64.max(0.35 * self.st.imp_peak).max(3.0 * noise_floor);
        let last_active = samples
            .iter()
            .rposition(|&s| f64::from(s.abs()) >= tail_thresh);
        if let Some(last_idx) = last_active
            && block_peak >= tail_thresh
        {
            self.st.imp_last_sample = block_start + last_idx;
            if block_peak >= self.st.imp_peak {
                self.st.imp_peak = block_peak;
                self.st.imp_rms = block_rms;
            }
            self.st.imp_noise_floor = self.st.imp_noise_floor.max(noise_floor);
            if self.imp_span_ms() > tail_cap_ms {
                self.st.imp_too_long = true;
                self.st.imp_wave.clear();
            } else if !self.st.imp_too_long {
                self.st.imp_wave.extend_from_slice(samples);
            }
            return (
                block_rms,
                block_peak,
                noise_floor,
                snr_ratio,
                false,
                None,
                None,
            );
        }

        let (imp_peak, imp_rms, imp_noise_floor) = (
            self.st.imp_peak,
            self.st.imp_rms,
            self.st.imp_noise_floor.max(1e-4),
        );
        self.push_noise_rms(block_rms);
        let wake_ev = self.finalize_impulse_internal();
        let rej = self.st.last_rejection_reason.clone();
        if self.st.last_candidate_accepted {
            (
                imp_rms,
                imp_peak,
                imp_noise_floor,
                imp_peak / imp_noise_floor,
                true,
                wake_ev,
                rej,
            )
        } else {
            (
                block_rms,
                block_peak,
                noise_floor,
                snr_ratio,
                false,
                wake_ev,
                rej,
            )
        }
    }

    pub(crate) fn process_f32_slice(&mut self, samples: &[f32], step: usize) -> Vec<WakeTuple> {
        let mut events: Vec<WakeTuple> = samples
            .chunks(step.max(1))
            .filter_map(|chunk| self.process_slice(chunk).5)
            .collect();
        events.extend(self.finalize_impulse_internal());
        events
    }
}

#[pymethods]
impl NativeDoubleClapDetector {
    #[new]
    #[pyo3(signature = (
        sample_rate = 16000,
        peak_min = 0.08,
        rms_ratio = 5.0,
        max_duration_ms = 140.0,
        min_gap_ms = 150.0,
        max_gap_ms = 750.0,
        cooldown_s = 2.0
    ))]
    fn new(
        sample_rate: usize,
        peak_min: f64,
        rms_ratio: f64,
        max_duration_ms: f64,
        min_gap_ms: f64,
        max_gap_ms: f64,
        cooldown_s: f64,
    ) -> Self {
        Self {
            sample_rate: sample_rate.max(1),
            peak_min,
            rms_ratio,
            max_duration_ms,
            min_gap_ms,
            max_gap_ms,
            cooldown_s,
            st: DetectorState::reset_new(),
            scratch_block: Vec::with_capacity(1024),
            scratch_pcm: Vec::new(),
            fft_planner: FftPlanner::new(),
            fft_buf: Vec::new(),
        }
    }

    fn process_block_with_telemetry(
        &mut self,
        py: Python<'_>,
        block: &Bound<'_, PyAny>,
    ) -> PyResult<BlockTelemetryTuple> {
        let mut tmp = std::mem::take(&mut self.scratch_block);
        let res = extract_f32_samples(py, block, &mut tmp);
        if let Err(err) = res {
            self.scratch_block = tmp;
            return Err(err);
        }
        let tel = self.process_slice(&tmp);
        self.scratch_block = tmp;
        Ok(tel)
    }

    fn process_block(
        &mut self,
        py: Python<'_>,
        block: &Bound<'_, PyAny>,
    ) -> PyResult<Option<WakeTuple>> {
        Ok(self.process_block_with_telemetry(py, block)?.5)
    }

    #[pyo3(signature = (pcm, block_samples = 512))]
    fn process_pcm(
        &mut self,
        py: Python<'_>,
        pcm: &Bound<'_, PyAny>,
        block_samples: usize,
    ) -> PyResult<Vec<WakeTuple>> {
        let step = block_samples.max(1);
        let mut tmp = std::mem::take(&mut self.scratch_pcm);
        if let Err(err) = extract_f32_samples(py, pcm, &mut tmp) {
            self.scratch_pcm = tmp;
            return Err(err);
        }
        let events = self.process_f32_slice(&tmp, step);
        self.scratch_pcm = tmp;
        Ok(events)
    }

    fn finalize_impulse(&mut self) -> Option<WakeTuple> {
        self.finalize_impulse_internal()
    }

    fn reset(&mut self) {
        self.st = DetectorState::reset_new();
    }
}

#[pyfunction]
fn resample_mono_i16<'py>(
    py: Python<'py>,
    samples: &Bound<'py, PyAny>,
    src_rate: i64,
    dst_rate: i64,
    out_len: i64,
) -> PyResult<Bound<'py, PyBytes>> {
    let out = if let Ok(b) = samples.cast::<PyBytes>() {
        crate::port::resample_mono_i16_bytes(b.as_bytes().to_vec(), 1, src_rate, dst_rate, out_len)
            .map_err(crate::error)?
    } else if let Ok(buf) = PyBuffer::<i16>::get(samples) {
        let shape = buf.shape();
        let channels = if shape.len() >= 2 { shape[1].max(1) } else { 1 };
        let flat = buf.to_vec(py)?;
        crate::port::resample_mono_i16_slice(&flat, channels, src_rate, dst_rate, out_len)
            .map_err(crate::error)?
    } else {
        return Err(pyo3::exceptions::PyTypeError::new_err(
            "Expected bytes or int16 buffer",
        ));
    };
    Ok(PyBytes::new(py, &out))
}

#[allow(clippy::too_many_arguments)]
pub(crate) fn detect_double_clap_i16_bytes(
    pcm_bytes: &[u8],
    sample_rate: i64,
    peak_min: f64,
    rms_ratio: f64,
    max_duration_ms: f64,
    min_gap_ms: f64,
    max_gap_ms: f64,
    cooldown_s: f64,
) -> Result<Vec<Vec<f64>>, String> {
    if sample_rate <= 0 || sample_rate > 384_000 {
        return Err(format!(
            "ValueError: sample_rate out of bounds: {sample_rate}"
        ));
    }
    for (name, val) in [
        ("peak_min", peak_min),
        ("rms_ratio", rms_ratio),
        ("max_duration_ms", max_duration_ms),
        ("min_gap_ms", min_gap_ms),
        ("max_gap_ms", max_gap_ms),
        ("cooldown_s", cooldown_s),
    ] {
        if !val.is_finite() {
            return Err(format!(
                "ValueError: non-finite DSP parameter {name}: {val}"
            ));
        }
    }
    let mut samples = Vec::new();
    push_i16_bytes_f32(pcm_bytes, &mut samples);
    if samples.is_empty() {
        return Ok(Vec::new());
    }
    let mut det = NativeDoubleClapDetector::new(
        sample_rate as usize,
        peak_min,
        rms_ratio,
        max_duration_ms,
        min_gap_ms,
        max_gap_ms,
        cooldown_s,
    );
    Ok(det
        .process_f32_slice(&samples, 512)
        .into_iter()
        .map(|(ts, p1, p2, gap)| vec![ts, p1, p2, gap])
        .collect())
}

#[pyfunction]
pub fn register_submodule(parent: &Bound<'_, PyModule>) -> PyResult<()> {
    let sub = PyModule::new(parent.py(), "audio_dsp")?;
    sub.add_class::<NativeDoubleClapDetector>()?;
    sub.add_function(wrap_pyfunction!(resample_mono_i16, &sub)?)?;
    for name in [
        "resample_mono_i16_bytes",
        "compute_block_stats_i16_bytes",
        "double_clap_detect_i16_bytes",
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
    fn detector_rejects_empty_and_resets_cleanly() {
        let mut det = NativeDoubleClapDetector::new(16_000, 0.08, 5.0, 140.0, 150.0, 750.0, 2.0);
        assert!(det.process_f32_slice(&[], 512).is_empty());
        det.reset();
        assert_eq!(det.st.total_samples, 0);
    }
}
