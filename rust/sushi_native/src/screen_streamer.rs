//! Smart-diff Win32 GDI BitBlt screen capture + integer downscale + Rust JPEG encoder.

use std::sync::{Mutex, MutexGuard};

use jpeg_encoder::{ColorType, Encoder, SamplingFactor};
use pyo3::prelude::*;
use pyo3::types::PyBytes;

use crate::port::{compute_tile_block_hash_u64, downscale_bgra_to_rgb_into};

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

fn fit_dimensions(sw: usize, sh: usize, mw: usize, mh: usize) -> (usize, usize) {
    if sw <= mw && sh <= mh {
        (sw, sh)
    } else if sw * mh >= sh * mw {
        (mw, ((sh * mw + sw / 2) / sw).clamp(1, mh))
    } else {
        (((sw * mh + sh / 2) / sh).clamp(1, mw), mh)
    }
}

/// Reusable zero-leak smart-diff desktop screen streamer backed by Win32 GDI `BitBlt`.
#[pyclass(name = "NativeScreenStreamer")]
pub struct NativeScreenStreamer {
    inner: Mutex<StreamerInner>,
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
        }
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

pub fn register_submodule(parent: &Bound<'_, PyModule>) -> PyResult<()> {
    let sub = PyModule::new(parent.py(), "screen_streamer")?;
    sub.add_class::<NativeScreenStreamer>()?;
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
}
