"""Pure-Python reference & fallback kernels for `sushi_native` PyO3 acceleration."""

from __future__ import annotations

import cmath
import math
import struct
from collections import deque
from typing import Any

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


_TILE_COLS = 32
_TILE_ROWS = 18
_FNV1A_OFFSET = 0xCBF29CE484222325
_FNV1A_PRIME = 0x100000001B3


def compute_tile_block_hash_bgra(bgra: bytes, width: int, height: int) -> bytes:
    """Compute a 64-bit (8-byte LE) FNV-1a hash over 32x18 6-bit quantized BGRA luma tiles."""
    if width <= 0 or height <= 0 or width > 16384 or height > 16384:
        return b"\x00" * 8
    need = width * height * 4
    if len(bgra) < need:
        return b"\x00" * 8
    xs = [((tx * 4 + 1) * width // 128, (tx * 4 + 3) * width // 128) for tx in range(_TILE_COLS)]
    ys = [((ty * 4 + 1) * height // 72, (ty * 4 + 3) * height // 72) for ty in range(_TILE_ROWS)]
    h = _FNV1A_OFFSET
    for y0, y1 in ys:
        row0 = y0 * width
        row1 = y1 * width
        for x0, x1 in xs:
            i0 = (row0 + x0) * 4
            i1 = (row0 + x1) * 4
            i2 = (row1 + x0) * 4
            i3 = (row1 + x1) * 4
            l0 = (77 * bgra[i0 + 2] + 150 * bgra[i0 + 1] + 29 * bgra[i0]) >> 8
            l1 = (77 * bgra[i1 + 2] + 150 * bgra[i1 + 1] + 29 * bgra[i1]) >> 8
            l2 = (77 * bgra[i2 + 2] + 150 * bgra[i2 + 1] + 29 * bgra[i2]) >> 8
            l3 = (77 * bgra[i3 + 2] + 150 * bgra[i3 + 1] + 29 * bgra[i3]) >> 8
            q = ((l0 + l1 + l2 + l3) >> 2) >> 2
            h = ((h ^ q) * _FNV1A_PRIME) & 0xFFFFFFFFFFFFFFFF
    return h.to_bytes(8, "little")


def downscale_bgra_to_rgb_bytes(
    bgra: bytes, src_w: int, src_h: int, dst_w: int, dst_h: int
) -> bytes:
    """Downscale/convert top-down BGRA bytes to tightly packed RGB24 bytes via 8-bit bilinear."""
    if src_w <= 0 or src_h <= 0 or dst_w <= 0 or dst_h <= 0:
        return b""
    if src_w > 16384 or src_h > 16384 or dst_w > 4096 or dst_h > 4096:
        raise ValueError("Image dimensions exceed maximum bounds")
    need = src_w * src_h * 4
    if len(bgra) < need:
        raise ValueError(f"bgra buffer too small: {len(bgra)} < {need}")

    if src_w == dst_w and src_h == dst_h:
        out = bytearray(dst_w * dst_h * 3)
        si = 0
        di = 0
        for _ in range(dst_w * dst_h):
            out[di] = bgra[si + 2]
            out[di + 1] = bgra[si + 1]
            out[di + 2] = bgra[si]
            si += 4
            di += 3
        return bytes(out)

    x_map: list[tuple[int, int, int]] = []
    for dx in range(dst_w):
        if dst_w == 1 or src_w == 1:
            x0, x1, wx = 0, 0, 0
        else:
            pos_fp = (dx * (src_w - 1) * 256) // (dst_w - 1)
            x0 = pos_fp >> 8
            wx = pos_fp & 0xFF
            x1 = x0 + 1 if x0 + 1 < src_w else x0
        x_map.append((x0 * 4, x1 * 4, wx))

    out = bytearray(dst_w * dst_h * 3)
    di = 0
    row_stride = src_w * 4
    for dy in range(dst_h):
        if dst_h == 1 or src_h == 1:
            y0, y1, wy = 0, 0, 0
        else:
            pos_fp = (dy * (src_h - 1) * 256) // (dst_h - 1)
            y0 = pos_fp >> 8
            wy = pos_fp & 0xFF
            y1 = y0 + 1 if y0 + 1 < src_h else y0
        iwy = 256 - wy
        r0_off = y0 * row_stride
        r1_off = y1 * row_stride
        for x0_4, x1_4, wx in x_map:
            iwx = 256 - wx
            w00 = iwx * iwy
            w10 = wx * iwy
            w01 = iwx * wy
            w11 = wx * wy
            p00 = r0_off + x0_4
            p10 = r0_off + x1_4
            p01 = r1_off + x0_4
            p11 = r1_off + x1_4
            out[di] = (
                bgra[p00 + 2] * w00
                + bgra[p10 + 2] * w10
                + bgra[p01 + 2] * w01
                + bgra[p11 + 2] * w11
            ) >> 16
            out[di + 1] = (
                bgra[p00 + 1] * w00
                + bgra[p10 + 1] * w10
                + bgra[p01 + 1] * w01
                + bgra[p11 + 1] * w11
            ) >> 16
            out[di + 2] = (
                bgra[p00] * w00 + bgra[p10] * w10 + bgra[p01] * w01 + bgra[p11] * w11
            ) >> 16
            di += 3
    return bytes(out)


def fit_skydive_dimensions(src_w: int, src_h: int, max_w: int, max_h: int) -> tuple[int, int]:
    """Compute aspect-preserving dimensions fitting within `(max_w, max_h)`."""
    if src_w <= 0 or src_h <= 0 or max_w <= 0 or max_h <= 0:
        return (0, 0)
    if src_w <= max_w and src_h <= max_h:
        return (src_w, src_h)
    if src_w * max_h >= src_h * max_w:
        return (max_w, max(1, min(max_h, (src_h * max_w + src_w // 2) // src_w)))
    return (max(1, min(max_w, (src_w * max_h + src_h // 2) // src_h)), max_h)


def encode_rgb_jpeg_bounded(
    rgb_img: Any,
    *,
    max_width: int = 960,
    max_height: int = 540,
    quality: int = 72,
    max_jpeg_bytes: int = 60 * 1024,
) -> bytes:
    """Resize PIL RGB image to <=max_width x max_height and encode JPEG <=max_jpeg_bytes."""
    import io

    from PIL import Image

    rgb = rgb_img.convert("RGB")
    try:
        if rgb.width > max_width or rgb.height > max_height:
            dw, dh = fit_skydive_dimensions(rgb.width, rgb.height, max_width, max_height)
            rgb = rgb.resize((dw, dh), Image.Resampling.BILINEAR)
        data = b""
        while True:
            for q in (quality, 56, 42, 30):
                out = io.BytesIO()
                rgb.save(out, format="JPEG", quality=q, optimize=True)
                data = out.getvalue()
                if len(data) <= max_jpeg_bytes:
                    return data
            cur_w, cur_h = rgb.size
            if cur_w <= 160 or cur_h <= 90:
                return data
            rgb = rgb.resize(
                (max(160, (cur_w * 3) // 4), max(90, (cur_h * 3) // 4)),
                Image.Resampling.BILINEAR,
            )
    finally:
        rgb.close()


class _PureScreenStreamerFallback:
    """Pure-Python smart-diff BGRA->JPEG fallback when `sushi_native` is absent."""

    def __init__(
        self,
        *,
        max_width: int = 960,
        max_height: int = 540,
        quality: int = 72,
        max_jpeg_bytes: int = 60 * 1024,
    ) -> None:
        self._max_width = max(160, min(1920, int(max_width)))
        self._max_height = max(90, min(1080, int(max_height)))
        self._quality = max(20, min(95, int(quality)))
        self._max_jpeg_bytes = max(8 * 1024, min(512 * 1024, int(max_jpeg_bytes)))
        self._last_hash: bytes = b""
        self._sct: Any | None = None

    def capture_if_changed(self) -> bytes | None:
        import mss

        if self._sct is None:
            self._sct = mss.mss()
        mon = self._sct.monitors[1] if len(self._sct.monitors) > 1 else self._sct.monitors[0]
        grab = self._sct.grab(mon)
        return self.process_bgra_if_changed(bytes(grab.bgra), grab.width, grab.height)

    def process_bgra_if_changed(self, bgra: bytes, width: int, height: int) -> bytes | None:
        from PIL import Image

        tile_hash = compute_tile_block_hash_bgra(bgra, width, height)
        if self._last_hash and tile_hash == self._last_hash:
            return None

        img = Image.frombytes("RGB", (width, height), bgra, "raw", "BGRX")
        try:
            data = encode_rgb_jpeg_bounded(
                img,
                max_width=self._max_width,
                max_height=self._max_height,
                quality=self._quality,
                max_jpeg_bytes=self._max_jpeg_bytes,
            )
        finally:
            img.close()
        self._last_hash = tile_hash
        return data

    def reset(self) -> None:
        self._last_hash = b""

    def close(self) -> None:
        self._last_hash = b""
        if self._sct is not None:
            self._sct.close()
            self._sct = None
