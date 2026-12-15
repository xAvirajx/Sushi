"""Pure-Python reference & fallback kernels for `sushi_native` PyO3 acceleration."""

from __future__ import annotations

import cmath
import math
import struct
from collections import deque

LLKHF_INJECTED = 0x10
LLKHF_LOWER_IL_INJECTED = 0x02
LLMHF_INJECTED = 0x01
LLMHF_LOWER_IL_INJECTED = 0x02

VK_ESCAPE = 0x1B
WM_KEYDOWN = 0x0100
WM_SYSKEYDOWN = 0x0104
WM_MOUSEMOVE = 0x0200
_PHYSICAL_MOUSE_BUTTON_MSGS = frozenset({0x0201, 0x0204, 0x0207, 0x020A, 0x020B})


def is_injected_keyboard_flags(flags: int) -> bool:
    """Return True when `KBDLLHOOKSTRUCT.flags` indicates synthetic/injected input."""
    return bool(flags & (LLKHF_INJECTED | LLKHF_LOWER_IL_INJECTED))


def is_injected_mouse_flags(flags: int) -> bool:
    """Return True when `MSLLHOOKSTRUCT.flags` indicates synthetic/injected input."""
    return bool(flags & (LLMHF_INJECTED | LLMHF_LOWER_IL_INJECTED))


def classify_ll_keyboard_event(
    vk_code: int,
    flags: int,
    wparam: int,
    monitoring_active: bool,
    already_triggered: bool,
) -> str | None:
    """Classify a `WH_KEYBOARD_LL` event; returns takeover reason or None."""
    if flags & (LLKHF_INJECTED | LLKHF_LOWER_IL_INJECTED):
        return None
    if wparam not in (WM_KEYDOWN, WM_SYSKEYDOWN):
        return None
    if not monitoring_active or already_triggered:
        return None
    return "escape_key" if vk_code == VK_ESCAPE else "keyboard_input"


def classify_ll_mouse_event(
    x: int,
    y: int,
    flags: int,
    wparam: int,
    expected_x: int,
    expected_y: int,
    deadzone_px: float,
    monitoring_active: bool,
    already_triggered: bool,
) -> list[float]:
    """Classify a `WH_MOUSE_LL` event.

    Returns `[update_expected (0|1), tripped (0|1), delta_px]`.
    """
    if flags & (LLMHF_INJECTED | LLMHF_LOWER_IL_INJECTED):
        return [1.0, 0.0, 0.0]
    if not monitoring_active or already_triggered:
        return [0.0, 0.0, 0.0]
    delta_px = math.hypot(x - expected_x, y - expected_y)
    if wparam == WM_MOUSEMOVE:
        if delta_px <= deadzone_px:
            return [0.0, 0.0, delta_px]
        return [0.0, 1.0, delta_px]
    if wparam in _PHYSICAL_MOUSE_BUTTON_MSGS:
        return [0.0, 1.0, delta_px]
    return [0.0, 0.0, 0.0]


def resample_mono_i16_bytes(
    pcm_bytes: bytes,
    channels: int,
    src_rate: int,
    dst_rate: int,
    out_len: int,
) -> bytes:
    """Resample interleaved int16 PCM bytes to mono `out_len` int16 PCM bytes."""
    if out_len <= 0:
        return b""
    if out_len > 1_000_000:
        raise ValueError(f"out_len exceeds maximum 1_000_000 (got {out_len})")
    ch = max(1, min(64, channels))
    sample_count = len(pcm_bytes) // 2
    frame_count = sample_count // ch
    if frame_count == 0:
        return b"\x00\x00" * out_len
    raw = struct.unpack(f"<{frame_count * ch}h", pcm_bytes[: frame_count * ch * 2])
    if ch > 1:
        mono: list[float] = []
        for i in range(frame_count):
            base = i * ch
            s = sum(raw[base : base + ch]) / ch
            # Match int16 mean-rounded behavior
            mono.append(float(max(-32768, min(32767, round(s)))))
    else:
        mono = [float(v) for v in raw]

    if src_rate == dst_rate and len(mono) == out_len:
        return struct.pack(f"<{out_len}h", *(max(-32768, min(32767, int(round(v)))) for v in mono))
    if len(mono) == 1:
        val = max(-32768, min(32767, int(round(mono[0]))))
        return struct.pack(f"<{out_len}h", *([val] * out_len))

    out_vals: list[int] = []
    n_in = len(mono)
    if out_len == 1:
        pos_list = [0.0]
    else:
        step = (n_in - 1) / (out_len - 1)
        pos_list = [i * step for i in range(out_len)]
    for pos in pos_list:
        lo = int(math.floor(pos))
        hi = min(n_in - 1, lo + 1)
        frac = pos - lo
        interp = mono[lo] * (1.0 - frac) + mono[hi] * frac
        clamped = max(-32768, min(32767, int(round(interp))))
        out_vals.append(clamped)
    return struct.pack(f"<{out_len}h", *out_vals)


def scan_honeytokens_plain(tokens: list[str], text: str) -> list[int]:
    """Return sorted indices of decoy `tokens` that appear verbatim in `text`."""
    if not text or not tokens:
        return []
    hits: list[int] = []
    for idx, tok in enumerate(tokens):
        if tok and tok in text:
            hits.append(idx)
    return hits


def scan_honeytokens_many_indices(tokens: list[str], texts: list[str]) -> list[tuple[int, int]]:
    """Return `(text_idx, token_idx)` hits across a batch of texts for Python fallback."""
    if not tokens or not texts:
        return []
    hits: list[tuple[int, int]] = []
    for t_idx, text in enumerate(texts):
        if not text:
            continue
        for k_idx in scan_honeytokens_plain(tokens, text):
            hits.append((t_idx, k_idx))
    return hits


class _PureHoneytokenScannerFallback:
    """Pure-Python fallback implementation for `HoneytokenScanner` when native is absent."""

    def __init__(self, pairs: list[tuple[str, str]]) -> None:
        self._labels: list[str] = [lbl for lbl, tok in pairs if tok]
        self._tokens: list[str] = [tok for _lbl, tok in pairs if tok]

    @property
    def token_count(self) -> int:
        return len(self._tokens)

    def rotate(self, pairs: list[tuple[str, str]]) -> int:
        self._labels = [lbl for lbl, tok in pairs if tok]
        self._tokens = [tok for _lbl, tok in pairs if tok]
        return len(self._tokens)

    def scan(self, text: str) -> list[str]:
        if not text:
            return []
        seen: list[str] = []
        for idx in scan_honeytokens_plain(self._tokens, text):
            lbl = self._labels[idx]
            if lbl not in seen:
                seen.append(lbl)
        return seen

    def contains_any(self, text: str) -> bool:
        return bool(text and scan_honeytokens_plain(self._tokens, text))

    def scan_many(self, texts: list[str]) -> list[tuple[int, str]]:
        return [
            (t_idx, self._labels[k_idx])
            for t_idx, k_idx in scan_honeytokens_many_indices(self._tokens, texts)
        ]


def _median_sorted(vals: deque[float]) -> float:
    if not vals:
        return 1e-4
    s = sorted(vals)
    n = len(s)
    mid = n // 2
    if n % 2 == 1:
        return s[mid]
    return 0.5 * (s[mid - 1] + s[mid])


def compute_block_stats_i16_bytes(pcm_bytes: bytes) -> list[float]:
    """Compute `[rms, peak]` for little-endian mono int16 PCM bytes."""
    n = len(pcm_bytes) // 2
    if n == 0:
        return [0.0, 0.0]
    samples = struct.unpack(f"<{n}h", pcm_bytes[: n * 2])
    peak = 0.0
    sq_sum = 0.0
    for s in samples:
        f = s / 32768.0
        af = abs(f)
        if af > peak:
            peak = af
        sq_sum += f * f
    return [math.sqrt(sq_sum / n), peak]


def _rfft_power_bins(windowed: list[float]) -> list[float]:
    """Pure-Python real FFT power spectrum `|X[k]|^2` for `0 <= k <= N // 2`."""
    n = len(windowed)
    if n == 0:
        return []
    # Fast Cooley-Tukey radix-2 FFT when n is a power of two (standard 256/512/1024 cases)
    if (n & (n - 1)) == 0:
        x: list[complex] = [complex(v, 0.0) for v in windowed]
        j = 0
        for i in range(1, n):
            bit = n >> 1
            while j & bit:
                j ^= bit
                bit >>= 1
            j ^= bit
            if i < j:
                x[i], x[j] = x[j], x[i]
        length = 2
        while length <= n:
            ang = -2.0 * math.pi / length
            wlen = complex(math.cos(ang), math.sin(ang))
            half = length >> 1
            for i in range(0, n, length):
                w = 1.0 + 0.0j
                for k in range(half):
                    u = x[i + k]
                    v = x[i + k + half] * w
                    x[i + k] = u + v
                    x[i + k + half] = u - v
                    w *= wlen
            length <<= 1
        return [abs(x[k]) ** 2 for k in range((n // 2) + 1)]
    rfft_bins = (n // 2) + 1
    out: list[float] = []
    two_pi_n = -2.0 * math.pi / n
    for k in range(rfft_bins):
        acc = 0.0j
        for t, val in enumerate(windowed):
            if val != 0.0:
                acc += val * cmath.exp(complex(0.0, two_pi_n * k * t))
        out.append(abs(acc) ** 2)
    return out


def _is_broadband_impulse_pure(
    imp_wave: list[float], core_first: int | None, core_last: int | None, sample_rate: int
) -> bool:
    if not imp_wave:
        return False
    if core_first is not None and core_last is not None:
        lo, hi = core_first, core_last + 1
    else:
        pk = max(range(len(imp_wave)), key=lambda i: abs(imp_wave[i]))
        lo, hi = pk, pk + 1
    min_win = min(256, len(imp_wave))
    if (hi - lo) < min_win:
        mid = (lo + hi) // 2
        lo = max(0, mid - min_win // 2)
        hi = min(len(imp_wave), lo + min_win)
        lo = max(0, hi - min_win)
    core_wave = imp_wave[lo:hi]
    n_fft = max(256, len(core_wave))
    if len(core_wave) >= 8:
        mean = sum(core_wave) / len(core_wave)
        denom = len(core_wave) - 1
        windowed = [
            (v - mean) * (0.5 * (1.0 - math.cos(2.0 * math.pi * idx / denom)))
            for idx, v in enumerate(core_wave)
        ]
    else:
        windowed = list(core_wave)
    if len(windowed) < n_fft:
        windowed.extend([0.0] * (n_fft - len(windowed)))
    spec = _rfft_power_bins(windowed)
    hi_hz = min(7500.0, 0.46 * sample_rate)
    lo_hz = min(200.0, 0.1 * hi_hz)
    band = [
        pwr
        for k, pwr in enumerate(spec)
        if lo_hz <= (k * sample_rate / n_fft) <= hi_hz
    ]
    if len(band) < 4:
        return True
    total = sum(band)
    if total <= 1e-18:
        return False
    band_pos = [b + 1e-18 for b in band]
    sum_pos = sum(band_pos)
    sfm = math.exp(sum(math.log(b) for b in band_pos) / len(band_pos)) / (sum_pos / len(band_pos))
    spectral_entropy = -sum((b / sum_pos) * math.log(b / sum_pos) for b in band_pos) / math.log(
        len(band_pos)
    )
    top3_share = sum(sorted(band)[-3:]) / total
    return sfm >= 0.02 and spectral_entropy >= 0.55 and top3_share <= 0.42


def _validate_dsp_params(
    sample_rate: int,
    peak_min: float,
    rms_ratio: float,
    max_duration_ms: float,
    min_gap_ms: float,
    max_gap_ms: float,
    cooldown_s: float,
) -> None:
    if sample_rate <= 0 or sample_rate > 384_000:
        raise ValueError(f"sample_rate out of bounds: {sample_rate}")
    for name, val in (
        ("peak_min", peak_min),
        ("rms_ratio", rms_ratio),
        ("max_duration_ms", max_duration_ms),
        ("min_gap_ms", min_gap_ms),
        ("max_gap_ms", max_gap_ms),
        ("cooldown_s", cooldown_s),
    ):
        if not math.isfinite(val):
            raise ValueError(f"non-finite DSP parameter {name}: {val}")


class _PureDoubleClapFallback:
    """Zero-dependency pure-Python reference Double-Clap DSP state machine."""

    def __init__(
        self,
        *,
        sample_rate: int = 16000,
        peak_min: float = 0.08,
        rms_ratio: float = 5.0,
        max_duration_ms: float = 140.0,
        min_gap_ms: float = 150.0,
        max_gap_ms: float = 750.0,
        cooldown_s: float = 2.0,
    ) -> None:
        _validate_dsp_params(
            sample_rate,
            peak_min,
            rms_ratio,
            max_duration_ms,
            min_gap_ms,
            max_gap_ms,
            cooldown_s,
        )
        self.sample_rate = sample_rate
        self.peak_min = peak_min
        self.rms_ratio = rms_ratio
        self.max_duration_ms = max_duration_ms
        self.min_gap_ms = min_gap_ms
        self.max_gap_ms = max_gap_ms
        self.cooldown_s = cooldown_s
        self.noise_rms: deque[float] = deque(maxlen=25)
        self.total_samples = 0
        self.in_impulse = False
        self.imp_start = 0
        self.imp_last = 0
        self.imp_peak = 0.0
        self.imp_noise_floor = 1e-4
        self.imp_wave: list[float] = []
        self.imp_too_long = False
        self.pending_clap: tuple[float, float] | None = None
        self.last_trigger_s: float | None = None
        self.chatter_until_s: float | None = None
        self.tail_cap_ms = max(450.0, max_duration_ms * 3.0)

    def finalize_impulse(self) -> list[float] | None:
        if not self.in_impulse:
            return None
        self.in_impulse = False
        wave = self.imp_wave
        self.imp_wave = []
        imp_snr = self.imp_peak / max(self.imp_noise_floor, 1e-4)
        if self.imp_peak < self.peak_min or imp_snr < self.rms_ratio:
            return None
        dur_ms = (self.imp_last - self.imp_start) / self.sample_rate * 1000.0
        c_first: int | None = None
        c_last: int | None = None
        if not self.imp_too_long and wave:
            thresh = max(0.02, 0.50 * self.imp_peak, 3.0 * self.imp_noise_floor)
            for idx, v in enumerate(wave):
                if abs(v) >= thresh:
                    if c_first is None:
                        c_first = idx
                    c_last = idx
            if c_first is not None and c_last is not None:
                dur_ms = (c_last - c_first) / self.sample_rate * 1000.0
        if self.imp_too_long or dur_ms > self.max_duration_ms:
            return None
        if wave and not _is_broadband_impulse_pure(wave, c_first, c_last, self.sample_rate):
            return None
        clap_s = self.imp_start / self.sample_rate
        if self.last_trigger_s is not None and (clap_s - self.last_trigger_s) < self.cooldown_s:
            return None
        if self.chatter_until_s is not None and clap_s < self.chatter_until_s:
            self.chatter_until_s = clap_s + (self.min_gap_ms / 1000.0)
            self.pending_clap = None
            return None
        if self.pending_clap is None:
            self.pending_clap = (clap_s, self.imp_peak)
            return None
        prev_s, prev_peak = self.pending_clap
        gap_ms = (clap_s - prev_s) * 1000.0
        if gap_ms < self.min_gap_ms:
            self.pending_clap = None
            self.chatter_until_s = clap_s + (self.min_gap_ms / 1000.0)
            return None
        if gap_ms <= self.max_gap_ms:
            self.pending_clap = None
            self.last_trigger_s = clap_s
            return [clap_s, prev_peak, self.imp_peak, gap_ms]
        self.pending_clap = (clap_s, self.imp_peak)
        return None

    def process_block_with_telemetry(
        self, blk: list[float]
    ) -> tuple[float, float, float, float, bool, list[float] | None, str | None]:
        """Process one float32 sample block and return `(rms, peak, floor, snr, cand, ev, rej)`."""
        if not blk:
            return (0.0, 0.0, 1e-4, 0.0, False, None, None)
        blk_start = self.total_samples
        self.total_samples += len(blk)
        blk_peak = max((abs(v) for v in blk), default=0.0)
        blk_rms = math.sqrt(sum(v * v for v in blk) / len(blk))
        floor = max(_median_sorted(self.noise_rms), 1e-4)
        snr = blk_peak / floor
        if not self.in_impulse:
            entry_t = max(0.02, 0.25 * blk_peak)
            active = [i for i, v in enumerate(blk) if abs(v) >= entry_t]
            if blk_peak >= self.peak_min and snr >= self.rms_ratio:
                first_i = active[0] if active else 0
                last_i = active[-1] if active else (len(blk) - 1)
                self.in_impulse = True
                self.imp_start = blk_start + first_i
                self.imp_last = blk_start + last_i
                self.imp_peak = blk_peak
                self.imp_noise_floor = floor
                span_ms = (self.imp_last - self.imp_start) / self.sample_rate * 1000.0
                self.imp_too_long = span_ms > self.tail_cap_ms
                self.imp_wave = [] if self.imp_too_long else list(blk)
            else:
                self.noise_rms.append(blk_rms)
            return (blk_rms, blk_peak, floor, snr, False, None, None)
        tail_t = max(0.02, 0.35 * self.imp_peak, 3.0 * floor)
        active = [i for i, v in enumerate(blk) if abs(v) >= tail_t]
        if active and blk_peak >= tail_t:
            self.imp_last = blk_start + active[-1]
            if blk_peak >= self.imp_peak:
                self.imp_peak = blk_peak
            self.imp_noise_floor = max(self.imp_noise_floor, floor)
            span_ms = (self.imp_last - self.imp_start) / self.sample_rate * 1000.0
            if span_ms > self.tail_cap_ms:
                self.imp_too_long = True
                self.imp_wave.clear()
            elif not self.imp_too_long:
                self.imp_wave.extend(blk)
            return (blk_rms, blk_peak, floor, snr, False, None, None)
        imp_peak = self.imp_peak
        imp_floor = max(self.imp_noise_floor, 1e-4)
        self.noise_rms.append(blk_rms)
        ev = self.finalize_impulse()
        if ev is not None:
            return (blk_rms, imp_peak, imp_floor, imp_peak / imp_floor, True, ev, None)
        return (blk_rms, blk_peak, floor, snr, False, None, None)

    def process_block(self, blk: list[float]) -> list[float] | None:
        return self.process_block_with_telemetry(blk)[5]


def double_clap_detect_i16_bytes(
    pcm_bytes: bytes,
    sample_rate: int = 16000,
    peak_min: float = 0.08,
    rms_ratio: float = 5.0,
    max_duration_ms: float = 140.0,
    min_gap_ms: float = 150.0,
    max_gap_ms: float = 750.0,
    cooldown_s: float = 2.0,
) -> list[list[float]]:
    """Detect double-clap events in mono int16 PCM bytes: `[[ts_s, p1, p2, gap_ms], ...]`."""
    det = _PureDoubleClapFallback(
        sample_rate=sample_rate,
        peak_min=peak_min,
        rms_ratio=rms_ratio,
        max_duration_ms=max_duration_ms,
        min_gap_ms=min_gap_ms,
        max_gap_ms=max_gap_ms,
        cooldown_s=cooldown_s,
    )
    n = len(pcm_bytes) // 2
    if n == 0:
        return []
    raw_i16 = struct.unpack(f"<{n}h", pcm_bytes[: n * 2])
    samples_f32 = [s / 32768.0 for s in raw_i16]
    events: list[list[float]] = []
    for offset in range(0, len(samples_f32), 512):
        ev = det.process_block(samples_f32[offset : offset + 512])
        if ev is not None:
            events.append(ev)
    tail_ev = det.finalize_impulse()
    if tail_ev is not None:
        events.append(tail_ev)
    return events
