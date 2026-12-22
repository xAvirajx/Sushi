use std::io::{Read, Write};
use std::net::TcpListener;
use std::path::Path;
use std::thread;
use std::time::{SystemTime, UNIX_EPOCH};

use sushi_launcher::{
    BrainLaunchSpec, LauncherChild, SINGLE_INSTANCE_MUTEX_NAME, SingleInstanceGuard, StartupFailure,
    check_health_once, classify_failure, request_graceful_shutdown, resolve_brain_launch_spec,
    verify_staged_update_manifest,
};

fn unique_temp_dir(prefix: &str) -> std::path::PathBuf {
    let nanos = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap()
        .as_nanos();
    let dir = std::env::temp_dir().join(format!("{prefix}_{nanos}_{}", std::process::id()));
    std::fs::create_dir_all(&dir).unwrap();
    dir
}

#[test]
fn single_instance_mutex_blocks_second_acquire_and_releases_on_drop() {
    assert_eq!(SINGLE_INSTANCE_MUTEX_NAME, r"Local\ProjectSushiLauncher");
    let unique = format!(
        r"Local\ProjectSushiLauncherTest_{}_{}",
        std::process::id(),
        SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap()
            .as_nanos()
    );
    let first = SingleInstanceGuard::acquire(&unique).expect("first acquire ok");
    assert!(first.is_some(), "first instance must acquire mutex");

    let second = SingleInstanceGuard::acquire(&unique).expect("second acquire ok");
    assert!(second.is_none(), "second instance must detect already running");

    drop(first);
    let third = SingleInstanceGuard::acquire(&unique).expect("re-acquire after drop ok");
    assert!(third.is_some(), "mutex must be released when guard drops");
}

#[test]
fn resolve_brain_launch_spec_prefers_bundled_python_and_rejects_shells() {
    let dir = unique_temp_dir("sushi_launcher_spec");
    let exe = dir.join("sushi_launcher.exe");
    std::fs::write(&exe, b"").unwrap();
    let bundled_py_dir = dir.join("python");
    std::fs::create_dir_all(&bundled_py_dir).unwrap();
    let bundled_pythonw = bundled_py_dir.join("pythonw.exe");
    std::fs::write(&bundled_pythonw, b"").unwrap();

    let spec = resolve_brain_launch_spec(Some(&exe), None, 8090, None).unwrap();
    assert_eq!(spec.program, bundled_pythonw);
    assert!(spec.args.contains(&"sushi".to_string()));
    assert!(spec.args.contains(&"start".to_string()));
    assert!(spec.args.contains(&"--with-tray".to_string()));
    assert!(spec.args.contains(&"--no-browser".to_string()));
    assert!(spec.args.contains(&"8090".to_string()));

    // Shell binaries must be refused (shell=False invariant)
    let cmd_path = Path::new(r"C:\Windows\System32\cmd.exe");
    let err = resolve_brain_launch_spec(Some(&exe), None, 8090, Some(cmd_path)).unwrap_err();
    assert!(matches!(err, StartupFailure::SpawnError { .. }));

    let _ = std::fs::remove_dir_all(&dir);
}

#[test]
fn health_poll_and_graceful_shutdown_talk_to_loopback_http() {
    let listener = TcpListener::bind("127.0.0.1:0").unwrap();
    let port = listener.local_addr().unwrap().port();

    let handle = thread::spawn(move || {
        // First request: /api/health
        let (mut stream, _) = listener.accept().unwrap();
        let mut buf = [0u8; 1024];
        let n = stream.read(&mut buf).unwrap();
        let req = String::from_utf8_lossy(&buf[..n]);
        assert!(req.starts_with("GET /api/health "));
        stream
            .write_all(
                b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: 15\r\n\r\n{\"status\":\"ok\"}",
            )
            .unwrap();

        // Second request: /api/lifecycle/shutdown
        let (mut stream2, _) = listener.accept().unwrap();
        let mut buf2 = [0u8; 2048];
        let n2 = stream2.read(&mut buf2).unwrap();
        let req2 = String::from_utf8_lossy(&buf2[..n2]);
        assert!(req2.starts_with("POST /api/lifecycle/shutdown "));
        assert!(req2.contains("test-shutdown-token"));
        stream2
            .write_all(
                b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: 11\r\n\r\n{\"ok\":true}",
            )
            .unwrap();
    });

    assert!(check_health_once(port).unwrap());
    assert!(request_graceful_shutdown(port, "test-shutdown-token"));
    handle.join().unwrap();
}

#[test]
fn failure_classification_produces_friendly_recovery_dialogs() {
    let audio_err = classify_failure(
        &["AudioDeviceUnavailableError: no input device".to_string()],
        8090,
        Some(1),
        false,
    );
    assert!(matches!(audio_err, StartupFailure::AudioDeviceMissing { .. }));
    let dlg_audio = audio_err.friendly_dialog_content(Path::new(r"C:\logs\launcher.log"));
    assert!(dlg_audio.body.to_lowercase().contains("microphone"));

    let port_err = classify_failure(
        &["OSError: [Errno 10048] address already in use".to_string()],
        8090,
        Some(1),
        false,
    );
    assert!(matches!(port_err, StartupFailure::PortInUse { port: 8090 }));
    let dlg_port = port_err.friendly_dialog_content(Path::new(r"C:\logs\launcher.log"));
    assert!(dlg_port.body.contains("8090"));
}

#[test]
fn verify_staged_update_manifest_rejects_bad_sha256_and_accepts_valid() {
    let dir = unique_temp_dir("sushi_launcher_upd");
    let pkg = dir.join("SushiSetup-next.exe");
    std::fs::write(&pkg, b"MZ-fake-installer-payload").unwrap();

    // Wrong SHA-256 must fail closed
    let manifest_bad = dir.join("pending_update.json");
    std::fs::write(
        &manifest_bad,
        format!(
            "{{\"version\":\"1.1.0\",\"installer_path\":\"{}\",\"sha256\":\"{}\"}}",
            pkg.display().to_string().replace('\\', "\\\\"),
            "0".repeat(64)
        ),
    )
    .unwrap();
    assert!(verify_staged_update_manifest(&manifest_bad).is_none());

    // Compute exact SHA-256 via simple hex helper or powershell? Let's test via real sha256 in Rust!
    // Wait: in test we know exact sha256 of "MZ-fake-installer-payload"
    // Let's compute it with sushi_launcher::sha256_file or known vector for "abc":
    // SHA256("abc") = ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad
    std::fs::write(&pkg, b"abc").unwrap();
    let manifest_ok = dir.join("pending_update_ok.json");
    std::fs::write(
        &manifest_ok,
        format!(
            "{{\"version\":\"1.1.0\",\"installer_path\":\"{}\",\"sha256\":\"ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad\"}}",
            pkg.display().to_string().replace('\\', "\\\\"),
        ),
    )
    .unwrap();
    assert_eq!(verify_staged_update_manifest(&manifest_ok), Some(pkg.clone()));

    let _ = std::fs::remove_dir_all(&dir);
}

#[test]
fn launcher_child_spawns_waits_for_health_and_shuts_down_cleanly() {
    use std::time::Duration;

    let repo_root = Path::new(env!("CARGO_MANIFEST_DIR"))
        .parent()
        .unwrap()
        .parent()
        .unwrap();
    let py = repo_root.join(".venv").join("Scripts").join("python.exe");
    if !py.is_file() {
        return;
    }

    let probe = TcpListener::bind("127.0.0.1:0").unwrap();
    let port = probe.local_addr().unwrap().port();
    drop(probe);

    let dir = unique_temp_dir("sushi_launcher_child");
    let log_path = dir.join("launcher.log");
    let script = format!(
        "import http.server, threading\n{body}\nhttp.server.HTTPServer(('127.0.0.1', {port}), H).serve_forever()\n",
        body = [
            "class H(http.server.BaseHTTPRequestHandler):",
            "    def log_message(self, *a): pass",
            "    def do_GET(self):",
            "        self.send_response(200)",
            "        self.end_headers()",
            "        self.wfile.write(b'{\"status\":\"ok\"}')",
            "    def do_POST(self):",
            "        self.send_response(200)",
            "        self.end_headers()",
            "        self.wfile.write(b'{\"ok\":true}')",
            "        threading.Thread(target=self.server.shutdown, daemon=True).start()",
        ]
        .join("\n"),
    );
    let spec = BrainLaunchSpec {
        program: py,
        args: vec!["-c".to_string(), script],
        working_dir: dir.clone(),
        isolated_python: false,
    };

    let mut child = LauncherChild::spawn(&spec, &log_path, &dir).unwrap();
    child.wait_for_health(port, Duration::from_secs(10)).unwrap();
    child.shutdown_cleanly(port, Duration::from_secs(5));

    assert!(log_path.is_file());
    let _ = std::fs::remove_dir_all(&dir);
}
