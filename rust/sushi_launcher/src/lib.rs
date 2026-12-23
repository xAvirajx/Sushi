//! Pure Win32 + Rust native launcher for Project Sushi (`shell=False`, no WebView2).

use std::collections::VecDeque;
use std::fs::{self, File, OpenOptions};
use std::io::{BufRead, BufReader, Read, Write};
use std::net::{SocketAddr, TcpStream};
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::sync::{Arc, Mutex};
use std::thread::{self, JoinHandle};
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

pub const SINGLE_INSTANCE_MUTEX_NAME: &str = r"Local\ProjectSushiLauncher";
pub const DEFAULT_PORT: u16 = 8090;
const TAIL_LIMIT: usize = 100;
const FORBIDDEN_SHELLS: &[&str] = &[
    "cmd",
    "cmd.exe",
    "powershell",
    "powershell.exe",
    "pwsh",
    "pwsh.exe",
    "bash",
    "bash.exe",
    "sh",
    "sh.exe",
];

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct BrainLaunchSpec {
    pub program: PathBuf,
    pub args: Vec<String>,
    pub working_dir: PathBuf,
    pub isolated_python: bool,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ErrorDialogContent {
    pub title: String,
    pub body: String,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum StartupFailure {
    PortInUse { port: u16 },
    AudioDeviceMissing { detail: String },
    MissingBrain { searched: Vec<String> },
    ChildExitedEarly { code: Option<i32>, tail: Vec<String> },
    HealthTimeout { port: u16, timeout_ms: u64, tail: Vec<String> },
    SpawnError { detail: String },
}

impl StartupFailure {
    pub fn friendly_dialog_content(&self, log_path: &Path) -> ErrorDialogContent {
        let log_str = log_path.display();
        match self {
            StartupFailure::PortInUse { port } => ErrorDialogContent {
                title: "Sushi could not start".to_string(),
                body: format!(
                    "Port {port} is already in use by another application.\n\n\
                     Close the other application or change SUSHI_PORT, then launch Sushi again.\n\n\
                     Logs: {log_str}\n\nOpen logs folder?"
                ),
            },
            StartupFailure::AudioDeviceMissing { detail } => ErrorDialogContent {
                title: "Sushi — Microphone unavailable".to_string(),
                body: format!(
                    "No working microphone or audio device could be initialized.\n\n\
                     Connect a microphone or check Windows Sound privacy settings, then try again.\n\n\
                     Details: {detail}\nLogs: {log_str}\n\nOpen logs folder?"
                ),
            },
            StartupFailure::MissingBrain { searched } => ErrorDialogContent {
                title: "Sushi — Missing backend files".to_string(),
                body: format!(
                    "Could not find the Sushi backend runtime.\n\n\
                     Re-run the Sushi installer to restore application files.\n\n\
                     Searched: {}\nLogs: {log_str}\n\nOpen logs folder?",
                    searched.join(", ")
                ),
            },
            StartupFailure::ChildExitedEarly { code, tail } => {
                let code_txt = code
                    .map(|c| c.to_string())
                    .unwrap_or_else(|| "signal".to_string());
                let snippet = format_tail(tail);
                ErrorDialogContent {
                    title: "Sushi stopped unexpectedly".to_string(),
                    body: format!(
                        "The Sushi backend exited before becoming ready (exit code: {code_txt}).\n\n\
                         {snippet}\nLogs: {log_str}\n\nOpen logs folder?"
                    ),
                }
            }
            StartupFailure::HealthTimeout {
                port,
                timeout_ms,
                tail,
            } => {
                let secs = (*timeout_ms as f64 / 1000.0).max(1.0);
                let snippet = format_tail(tail);
                ErrorDialogContent {
                    title: "Sushi startup timed out".to_string(),
                    body: format!(
                        "Sushi did not respond on 127.0.0.1:{port} within {secs:.0}s.\n\n\
                         {snippet}\nLogs: {log_str}\n\nOpen logs folder?"
                    ),
                }
            }
            StartupFailure::SpawnError { detail } => ErrorDialogContent {
                title: "Sushi could not launch".to_string(),
                body: format!(
                    "Failed to start the Sushi backend process safely.\n\n\
                     Details: {detail}\nLogs: {log_str}\n\nOpen logs folder?"
                ),
            },
        }
    }
}

fn format_tail(tail: &[String]) -> String {
    if tail.is_empty() {
        return String::new();
    }
    let start = tail.len().saturating_sub(6);
    format!("Recent output:\n{}\n", tail[start..].join("\n"))
}

#[cfg(windows)]
mod win_impl {
    use std::ffi::OsStr;
    use std::os::windows::ffi::OsStrExt;
    use std::os::windows::io::AsRawHandle;
    use std::process::Child;

    use windows::Win32::Foundation::{CloseHandle, ERROR_ALREADY_EXISTS, GetLastError, HANDLE};
    use windows::Win32::System::JobObjects::{
        AssignProcessToJobObject, CreateJobObjectW, JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE,
        JOBOBJECT_EXTENDED_LIMIT_INFORMATION, JobObjectExtendedLimitInformation,
        SetInformationJobObject,
    };
    use windows::Win32::System::Threading::{CreateMutexW, ReleaseMutex};
    use windows::Win32::UI::WindowsAndMessaging::{
        IDYES, MB_ICONERROR, MB_ICONINFORMATION, MB_OK, MB_SETFOREGROUND, MB_YESNO, MessageBoxW,
    };
    use windows::core::PCWSTR;

    pub fn to_wide_null(s: &str) -> Vec<u16> {
        OsStr::new(s).encode_wide().chain(Some(0)).collect()
    }

    pub struct MutexHandle(HANDLE);

    unsafe impl Send for MutexHandle {}
    unsafe impl Sync for MutexHandle {}

    impl Drop for MutexHandle {
        fn drop(&mut self) {
            unsafe {
                let _ = ReleaseMutex(self.0);
                let _ = CloseHandle(self.0);
            }
        }
    }

    pub fn acquire_mutex(name: &str) -> Result<Option<MutexHandle>, String> {
        let wide = to_wide_null(name);
        let handle = unsafe { CreateMutexW(None, true, PCWSTR(wide.as_ptr())) }
            .map_err(|e| format!("CreateMutexW failed: {e}"))?;
        let last_err = unsafe { GetLastError() };
        if last_err == ERROR_ALREADY_EXISTS {
            unsafe {
                let _ = CloseHandle(handle);
            }
            return Ok(None);
        }
        Ok(Some(MutexHandle(handle)))
    }

    pub struct JobGuard(HANDLE);

    unsafe impl Send for JobGuard {}
    unsafe impl Sync for JobGuard {}

    impl Drop for JobGuard {
        fn drop(&mut self) {
            unsafe {
                let _ = CloseHandle(self.0);
            }
        }
    }

    pub fn bind_child_to_kill_job(child: &Child) -> Result<JobGuard, String> {
        let job = unsafe { CreateJobObjectW(None, PCWSTR::null()) }
            .map_err(|e| format!("CreateJobObjectW failed: {e}"))?;
        let mut info = JOBOBJECT_EXTENDED_LIMIT_INFORMATION::default();
        info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
        let ok = unsafe {
            SetInformationJobObject(
                job,
                JobObjectExtendedLimitInformation,
                (&raw const info).cast(),
                std::mem::size_of::<JOBOBJECT_EXTENDED_LIMIT_INFORMATION>() as u32,
            )
        };
        if let Err(e) = ok {
            unsafe {
                let _ = CloseHandle(job);
            }
            return Err(format!("SetInformationJobObject failed: {e}"));
        }
        let proc_handle = HANDLE(child.as_raw_handle());
        if let Err(e) = unsafe { AssignProcessToJobObject(job, proc_handle) } {
            unsafe {
                let _ = CloseHandle(job);
            }
            return Err(format!("AssignProcessToJobObject failed: {e}"));
        }
        Ok(JobGuard(job))
    }

    pub fn show_error_yes_no(title: &str, body: &str) -> bool {
        let t = to_wide_null(title);
        let b = to_wide_null(body);
        let res = unsafe {
            MessageBoxW(
                None,
                PCWSTR(b.as_ptr()),
                PCWSTR(t.as_ptr()),
                MB_YESNO | MB_ICONERROR | MB_SETFOREGROUND,
            )
        };
        res == IDYES
    }

    pub fn show_info_ok(title: &str, body: &str) {
        let t = to_wide_null(title);
        let b = to_wide_null(body);
        unsafe {
            let _ = MessageBoxW(
                None,
                PCWSTR(b.as_ptr()),
                PCWSTR(t.as_ptr()),
                MB_OK | MB_ICONINFORMATION | MB_SETFOREGROUND,
            );
        }
    }
}

#[cfg(not(windows))]
mod win_impl {
    use std::process::Child;

    pub struct MutexHandle;
    pub struct JobGuard;

    pub fn acquire_mutex(_name: &str) -> Result<Option<MutexHandle>, String> {
        Ok(Some(MutexHandle))
    }

    pub fn bind_child_to_kill_job(_child: &Child) -> Result<JobGuard, String> {
        Ok(JobGuard)
    }

    pub fn show_error_yes_no(_title: &str, _body: &str) -> bool {
        false
    }

    pub fn show_info_ok(_title: &str, _body: &str) {}
}

pub struct SingleInstanceGuard {
    _inner: win_impl::MutexHandle,
}

impl SingleInstanceGuard {
    pub fn acquire(name: &str) -> Result<Option<Self>, String> {
        Ok(win_impl::acquire_mutex(name)?.map(|inner| Self { _inner: inner }))
    }
}

fn validate_not_shell(path: &Path) -> Result<(), StartupFailure> {
    let fname = path
        .file_name()
        .and_then(|n| n.to_str())
        .unwrap_or("")
        .to_ascii_lowercase();
    if FORBIDDEN_SHELLS.contains(&fname.as_str())
        || fname.ends_with(".bat")
        || fname.ends_with(".cmd")
        || fname.ends_with(".ps1")
    {
        return Err(StartupFailure::SpawnError {
            detail: format!("Refusing shell/script executable '{}'", path.display()),
        });
    }
    Ok(())
}

fn build_python_args(port: u16, isolated: bool, extra_args: &[String]) -> Vec<String> {
    let mut args = Vec::new();
    if isolated {
        args.push("-I".to_string());
    }
    args.extend([
        "-B".to_string(),
        "-m".to_string(),
        "sushi".to_string(),
        "start".to_string(),
        "--with-tray".to_string(),
        "--no-browser".to_string(),
        "--host".to_string(),
        "127.0.0.1".to_string(),
        "--port".to_string(),
        port.to_string(),
    ]);
    args.extend(extra_args.iter().cloned());
    args
}

/// Switch a resolved launch spec from quiet tray boot to first-run BYOK setup launch.
pub fn enable_first_run_byok(spec: &mut BrainLaunchSpec) {
    if let Some(slot) = spec.args.iter_mut().find(|a| a.as_str() == "--no-browser") {
        *slot = "--open-app".to_string();
    } else if !spec.args.iter().any(|a| a == "--open-app") {
        spec.args.push("--open-app".to_string());
    }
    if !spec.args.iter().any(|a| a == "--open-byok") {
        spec.args.push("--open-byok".to_string());
    }
}

/// Copy bundled voice/VAD models from `<app_dir>/models` into `<data_dir>/models` when missing.
pub fn seed_bundled_runtime_assets(app_dir: &Path, data_dir: &Path) {
    let bundled_models = app_dir.join("models");
    if !bundled_models.is_dir() {
        return;
    }
    let dest_models = data_dir.join("models");
    if fs::create_dir_all(&dest_models).is_err() {
        return;
    }
    let Ok(entries) = fs::read_dir(&bundled_models) else {
        return;
    };
    for entry in entries.flatten() {
        let src_path = entry.path();
        if !src_path.is_file() {
            continue;
        }
        let target = dest_models.join(entry.file_name());
        if !target.exists() {
            let _ = fs::copy(&src_path, &target);
        }
    }
}

pub fn resolve_brain_launch_spec(
    exe_path: Option<&Path>,
    repo_root: Option<&Path>,
    port: u16,
    override_bin: Option<&Path>,
) -> Result<BrainLaunchSpec, StartupFailure> {
    let mut searched = Vec::new();

    if let Some(bin) = override_bin {
        validate_not_shell(bin)?;
        if bin.is_file() {
            let wd = repo_root
                .map(PathBuf::from)
                .or_else(|| bin.parent().map(PathBuf::from))
                .unwrap_or_else(|| PathBuf::from("."));
            return Ok(BrainLaunchSpec {
                program: bin.to_path_buf(),
                args: build_python_args(port, false, &[]),
                working_dir: wd,
                isolated_python: false,
            });
        }
        searched.push(bin.display().to_string());
    }

    if let Some(exe) = exe_path
        && let Some(exe_dir) = exe.parent()
    {
        let bundled_dirs = [
            exe_dir.join("python"),
            exe_dir
                .parent()
                .map(|p| p.join("brain").join("python"))
                .unwrap_or_else(|| exe_dir.join("brain").join("python")),
        ];
        for py_dir in bundled_dirs {
            for candidate_name in ["pythonw.exe", "python.exe"] {
                let cand = py_dir.join(candidate_name);
                searched.push(cand.display().to_string());
                if cand.is_file() {
                    let wd = exe_dir.to_path_buf();
                    return Ok(BrainLaunchSpec {
                        program: cand,
                        args: build_python_args(port, true, &[]),
                        working_dir: wd,
                        isolated_python: true,
                    });
                }
            }
        }
    }

    let mut root_candidates: Vec<PathBuf> = Vec::new();
    if let Some(r) = repo_root {
        root_candidates.push(r.to_path_buf());
    }
    if let Some(exe) = exe_path {
        let mut cur = exe.parent();
        for _ in 0..6 {
            if let Some(dir) = cur {
                if dir.join("pyproject.toml").is_file() {
                    root_candidates.push(dir.to_path_buf());
                }
                cur = dir.parent();
            }
        }
    }
    if let Ok(cwd) = std::env::current_dir()
        && cwd.join("pyproject.toml").is_file()
    {
        root_candidates.push(cwd);
    }

    for root in root_candidates {
        for candidate_name in ["pythonw.exe", "python.exe"] {
            let cand = root.join(".venv").join("Scripts").join(candidate_name);
            searched.push(cand.display().to_string());
            if cand.is_file() {
                return Ok(BrainLaunchSpec {
                    program: cand,
                    args: build_python_args(port, false, &[]),
                    working_dir: root,
                    isolated_python: false,
                });
            }
        }
    }

    Err(StartupFailure::MissingBrain { searched })
}

pub fn classify_failure(
    tail: &[String],
    port: u16,
    exit_code: Option<i32>,
    timed_out: bool,
) -> StartupFailure {
    let joined = tail.join("\n").to_ascii_lowercase();
    if joined.contains("address already in use")
        || joined.contains("errno 10048")
        || joined.contains("winerror 10048")
        || joined.contains("port") && joined.contains("in use")
    {
        return StartupFailure::PortInUse { port };
    }
    if joined.contains("audiodeviceunavailableerror")
        || joined.contains("portaudioerror")
        || joined.contains("no input device")
        || joined.contains("error querying device")
    {
        let detail = tail
            .iter()
            .rev()
            .find(|l| !l.trim().is_empty())
            .cloned()
            .unwrap_or_else(|| "Audio device unavailable".to_string());
        return StartupFailure::AudioDeviceMissing { detail };
    }
    if timed_out {
        return StartupFailure::HealthTimeout {
            port,
            timeout_ms: 30_000,
            tail: tail.to_vec(),
        };
    }
    StartupFailure::ChildExitedEarly {
        code: exit_code,
        tail: tail.to_vec(),
    }
}

pub fn check_health_once(port: u16) -> Result<bool, String> {
    let addr: SocketAddr = format!("127.0.0.1:{port}")
        .parse()
        .map_err(|e| format!("Invalid port {port}: {e}"))?;
    let mut stream = TcpStream::connect_timeout(&addr, Duration::from_millis(500))
        .map_err(|e| format!("connect failed: {e}"))?;
    let _ = stream.set_read_timeout(Some(Duration::from_millis(800)));
    let _ = stream.set_write_timeout(Some(Duration::from_millis(500)));

    let req = format!(
        "GET /api/health HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nConnection: close\r\n\r\n"
    );
    stream
        .write_all(req.as_bytes())
        .map_err(|e| format!("write failed: {e}"))?;
    let mut buf = vec![0u8; 8192];
    let mut total = 0usize;
    loop {
        match stream.read(&mut buf[total..]) {
            Ok(0) => break,
            Ok(n) => {
                total += n;
                if total >= buf.len() {
                    break;
                }
            }
            Err(_) => break,
        }
    }
    let resp = String::from_utf8_lossy(&buf[..total]);
    let status_ok = resp.starts_with("HTTP/1.1 200") || resp.starts_with("HTTP/1.0 200");
    let body_ok = resp.contains("\"status\":\"ok\"") || resp.contains("\"status\": \"ok\"");
    Ok(status_ok && body_ok)
}

pub fn is_port_occupied_by_other(port: u16) -> bool {
    let addr: SocketAddr = match format!("127.0.0.1:{port}").parse() {
        Ok(a) => a,
        Err(_) => return false,
    };
    if TcpStream::connect_timeout(&addr, Duration::from_millis(250)).is_err() {
        return false;
    }
    !matches!(check_health_once(port), Ok(true))
}

pub fn request_graceful_shutdown(port: u16, token: &str) -> bool {
    let addr: SocketAddr = match format!("127.0.0.1:{port}").parse() {
        Ok(a) => a,
        Err(_) => return false,
    };
    let mut stream = match TcpStream::connect_timeout(&addr, Duration::from_millis(500)) {
        Ok(s) => s,
        Err(_) => return false,
    };
    let _ = stream.set_read_timeout(Some(Duration::from_millis(1000)));
    let _ = stream.set_write_timeout(Some(Duration::from_millis(500)));

    let req = format!(
        "POST /api/lifecycle/shutdown HTTP/1.1\r\n\
         Host: 127.0.0.1:{port}\r\n\
         X-Sushi-Launcher-Token: {token}\r\n\
         Content-Length: 0\r\n\
         Connection: close\r\n\r\n"
    );
    if stream.write_all(req.as_bytes()).is_err() {
        return false;
    }
    let mut buf = [0u8; 512];
    match stream.read(&mut buf) {
        Ok(n) if n > 0 => {
            let head = String::from_utf8_lossy(&buf[..n]);
            head.starts_with("HTTP/1.1 200")
                || head.starts_with("HTTP/1.1 202")
                || head.starts_with("HTTP/1.0 200")
        }
        _ => false,
    }
}

pub fn sha256_file_hex(path: &Path) -> std::io::Result<String> {
    const K: [u32; 64] = [
        0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4,
        0xab1c5ed5, 0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe,
        0x9bdc06a7, 0xc19bf174, 0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc, 0x2de92c6f,
        0x4a7484aa, 0x5cb0a9dc, 0x76f988da, 0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7,
        0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967, 0x27b70a85, 0x2e1b2138, 0x4d2c6dfc,
        0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85, 0xa2bfe8a1, 0xa81a664b,
        0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070, 0x19a4c116,
        0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3,
        0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7,
        0xc67178f2,
    ];
    let mut h: [u32; 8] = [
        0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a, 0x510e527f, 0x9b05688c, 0x1f83d9ab,
        0x5be0cd19,
    ];
    let mut data = fs::read(path)?;
    let bit_len = (data.len() as u64) * 8;
    data.push(0x80);
    while (data.len() % 64) != 56 {
        data.push(0);
    }
    data.extend_from_slice(&bit_len.to_be_bytes());

    for chunk in data.chunks_exact(64) {
        let mut w = [0u32; 64];
        for (i, word) in w[..16].iter_mut().enumerate() {
            let j = i * 4;
            *word = u32::from_be_bytes([chunk[j], chunk[j + 1], chunk[j + 2], chunk[j + 3]]);
        }
        for i in 16..64 {
            let s0 = w[i - 15].rotate_right(7) ^ w[i - 15].rotate_right(18) ^ (w[i - 15] >> 3);
            let s1 = w[i - 2].rotate_right(17) ^ w[i - 2].rotate_right(19) ^ (w[i - 2] >> 10);
            w[i] = w[i - 16]
                .wrapping_add(s0)
                .wrapping_add(w[i - 7])
                .wrapping_add(s1);
        }
        let [mut a, mut b, mut c, mut d, mut e, mut f, mut g, mut hh] = h;
        for i in 0..64 {
            let s1 = e.rotate_right(6) ^ e.rotate_right(11) ^ e.rotate_right(25);
            let ch = (e & f) ^ ((!e) & g);
            let temp1 = hh
                .wrapping_add(s1)
                .wrapping_add(ch)
                .wrapping_add(K[i])
                .wrapping_add(w[i]);
            let s0 = a.rotate_right(2) ^ a.rotate_right(13) ^ a.rotate_right(22);
            let maj = (a & b) ^ (a & c) ^ (b & c);
            let temp2 = s0.wrapping_add(maj);
            hh = g;
            g = f;
            f = e;
            e = d.wrapping_add(temp1);
            d = c;
            c = b;
            b = a;
            a = temp1.wrapping_add(temp2);
        }
        h[0] = h[0].wrapping_add(a);
        h[1] = h[1].wrapping_add(b);
        h[2] = h[2].wrapping_add(c);
        h[3] = h[3].wrapping_add(d);
        h[4] = h[4].wrapping_add(e);
        h[5] = h[5].wrapping_add(f);
        h[6] = h[6].wrapping_add(g);
        h[7] = h[7].wrapping_add(hh);
    }

    let mut out = String::with_capacity(64);
    for word in h {
        use std::fmt::Write;
        let _ = write!(out, "{word:08x}");
    }
    Ok(out)
}

fn extract_json_string(json: &str, key: &str) -> Option<String> {
    let needle = format!("\"{key}\"");
    let idx = json.find(&needle)?;
    let after_key = &json[idx + needle.len()..];
    let colon = after_key.find(':')?;
    let rest = after_key[colon + 1..].trim_start();
    if !rest.starts_with('"') {
        return None;
    }
    let mut out = String::new();
    let mut chars = rest[1..].chars();
    while let Some(c) = chars.next() {
        match c {
            '"' => return Some(out),
            '\\' => match chars.next()? {
                '\\' => out.push('\\'),
                '"' => out.push('"'),
                'n' => out.push('\n'),
                'r' => out.push('\r'),
                't' => out.push('\t'),
                other => out.push(other),
            },
            other => out.push(other),
        }
    }
    None
}

pub fn verify_staged_update_manifest(manifest_path: &Path) -> Option<PathBuf> {
    let raw = fs::read_to_string(manifest_path).ok()?;
    let installer_str = extract_json_string(&raw, "installer_path")?;
    let expected_sha = extract_json_string(&raw, "sha256")?.to_ascii_lowercase();
    if expected_sha.len() != 64 || !expected_sha.bytes().all(|b| b.is_ascii_hexdigit()) {
        return None;
    }
    let installer_path = PathBuf::from(installer_str);
    if !installer_path.is_file() {
        return None;
    }
    let actual_sha = sha256_file_hex(&installer_path).ok()?;
    if actual_sha != expected_sha {
        return None;
    }
    Some(installer_path)
}

pub fn apply_staged_update_on_quit(data_dir: &Path) -> bool {
    let manifest_path = data_dir.join("updates").join("pending_update.json");
    if !manifest_path.is_file() {
        return false;
    }
    let Some(installer_path) = verify_staged_update_manifest(&manifest_path) else {
        let _ = fs::remove_file(&manifest_path);
        return false;
    };
    let _ = fs::remove_file(&manifest_path);
    let mut cmd = Command::new(&installer_path);
    cmd.arg("/SILENT");
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        const CREATE_NO_WINDOW: u32 = 0x0800_0000;
        cmd.creation_flags(CREATE_NO_WINDOW);
    }
    cmd.spawn().is_ok()
}

pub fn generate_shutdown_token() -> String {
    let nanos = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default()
        .as_nanos();
    format!("sushi_quit_{}_{}", std::process::id(), nanos)
}

pub struct LauncherChild {
    child: Child,
    _job: Option<win_impl::JobGuard>,
    tail: Arc<Mutex<VecDeque<String>>>,
    readers: Vec<JoinHandle<()>>,
    pub shutdown_token: String,
}

impl LauncherChild {
    pub fn spawn(
        spec: &BrainLaunchSpec,
        log_path: &Path,
        data_dir: &Path,
    ) -> Result<Self, StartupFailure> {
        validate_not_shell(&spec.program)?;
        if let Some(parent) = log_path.parent() {
            let _ = fs::create_dir_all(parent);
        }
        let log_file = OpenOptions::new()
            .create(true)
            .append(true)
            .open(log_path)
            .ok();
        let shared_log = Arc::new(Mutex::new(log_file));
        let token = generate_shutdown_token();

        let mut cmd = Command::new(&spec.program);
        cmd.args(&spec.args)
            .current_dir(&spec.working_dir)
            .env("NO_PROXY", "127.0.0.1,localhost")
            .env("SUSHI_LAUNCHER_SHUTDOWN_TOKEN", &token)
            .env("SUSHI_DATA_DIR", data_dir)
            .stdin(Stdio::null())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped());

        // Production defaults when not explicitly overridden in the user environment
        for (key, val) in [
            ("SUSHI_TARGET_RAM_MB", "1024"),
            ("SUSHI_MAX_RAM_MB", "1536"),
            ("SUSHI_TRAY_ENABLED", "true"),
        ] {
            if std::env::var_os(key).is_none() {
                cmd.env(key, val);
            }
        }
        let bundled_cfg = spec.working_dir.join("config");
        if std::env::var_os("SUSHI_CONFIG_DIR").is_none() && bundled_cfg.is_dir() {
            cmd.env("SUSHI_CONFIG_DIR", &bundled_cfg);
        }

        #[cfg(windows)]
        {
            use std::os::windows::process::CommandExt;
            const CREATE_NO_WINDOW: u32 = 0x0800_0000;
            cmd.creation_flags(CREATE_NO_WINDOW);
        }

        let mut child = cmd.spawn().map_err(|e| StartupFailure::SpawnError {
            detail: format!("Cannot launch '{}': {e}", spec.program.display()),
        })?;
        let job = win_impl::bind_child_to_kill_job(&child).ok();

        let tail = Arc::new(Mutex::new(VecDeque::with_capacity(TAIL_LIMIT)));
        let mut readers = Vec::new();
        if let Some(out) = child.stdout.take() {
            readers.push(spawn_log_reader(out, tail.clone(), shared_log.clone()));
        }
        if let Some(err) = child.stderr.take() {
            readers.push(spawn_log_reader(err, tail.clone(), shared_log));
        }

        Ok(Self {
            child,
            _job: job,
            tail,
            readers,
            shutdown_token: token,
        })
    }

    pub fn tail_lines(&self) -> Vec<String> {
        self.tail
            .lock()
            .map(|g| g.iter().cloned().collect())
            .unwrap_or_default()
    }

    pub fn wait_for_health(&mut self, port: u16, timeout: Duration) -> Result<(), StartupFailure> {
        let start = Instant::now();
        loop {
            if let Ok(Some(status)) = self.child.try_wait() {
                let lines = self.tail_lines();
                return Err(classify_failure(&lines, port, status.code(), false));
            }
            if matches!(check_health_once(port), Ok(true)) {
                return Ok(());
            }
            if start.elapsed() >= timeout {
                let lines = self.tail_lines();
                let mut fail = classify_failure(&lines, port, None, true);
                if let StartupFailure::HealthTimeout { timeout_ms, .. } = &mut fail {
                    *timeout_ms = timeout.as_millis() as u64;
                }
                return Err(fail);
            }
            thread::sleep(Duration::from_millis(200));
        }
    }

    pub fn wait_until_exit(&mut self) -> Option<i32> {
        loop {
            match self.child.try_wait() {
                Ok(Some(status)) => return status.code(),
                Ok(None) => thread::sleep(Duration::from_millis(250)),
                Err(_) => return None,
            }
        }
    }

    pub fn shutdown_cleanly(&mut self, port: u16, grace: Duration) {
        if let Ok(Some(_)) = self.child.try_wait() {
            self.join_readers();
            return;
        }
        let _ = request_graceful_shutdown(port, &self.shutdown_token);
        let deadline = Instant::now() + grace;
        while Instant::now() < deadline {
            if matches!(self.child.try_wait(), Ok(Some(_))) {
                self.join_readers();
                return;
            }
            thread::sleep(Duration::from_millis(100));
        }
        let _ = self.child.kill();
        let _ = self.child.wait();
        self.join_readers();
    }

    fn join_readers(&mut self) {
        for handle in self.readers.drain(..) {
            let _ = handle.join();
        }
    }
}

fn spawn_log_reader(
    stream: impl Read + Send + 'static,
    tail: Arc<Mutex<VecDeque<String>>>,
    log_file: Arc<Mutex<Option<File>>>,
) -> JoinHandle<()> {
    thread::spawn(move || {
        let mut reader = BufReader::new(stream);
        let mut line = String::new();
        while matches!(reader.read_line(&mut line), Ok(n) if n > 0) {
            let clean = line.trim_end_matches(&['\r', '\n'][..]).to_string();
            if let Ok(mut file_guard) = log_file.lock()
                && let Some(f) = file_guard.as_mut()
            {
                let _ = writeln!(f, "{clean}");
            }
            if let Ok(mut q) = tail.lock() {
                if q.len() >= TAIL_LIMIT {
                    q.pop_front();
                }
                q.push_back(clean);
            }
            line.clear();
        }
    })
}

pub fn present_failure_dialog(failure: &StartupFailure, log_path: &Path) {
    let content = failure.friendly_dialog_content(log_path);
    if win_impl::show_error_yes_no(&content.title, &content.body)
        && let Some(log_dir) = log_path.parent()
    {
        let _ = fs::create_dir_all(log_dir);
        let mut cmd = Command::new("explorer.exe");
        cmd.arg(log_dir);
        let _ = cmd.spawn();
    }
}

pub fn show_already_running_dialog(port: u16) {
    win_impl::show_info_ok(
        "Sushi is already running",
        &format!(
            "Sushi is already active in your system tray.\n\n\
             Local workbench: http://127.0.0.1:{port}/"
        ),
    );
}
