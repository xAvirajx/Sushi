#![cfg_attr(not(test), windows_subsystem = "windows")]

use std::path::PathBuf;
use std::process::ExitCode;
use std::time::Duration;

use sushi_launcher::{
    DEFAULT_PORT, LauncherChild, SINGLE_INSTANCE_MUTEX_NAME, SingleInstanceGuard, StartupFailure,
    apply_staged_update_on_quit, check_health_once, enable_first_run_byok,
    is_port_occupied_by_other, present_failure_dialog, resolve_brain_launch_spec,
    seed_bundled_runtime_assets, show_already_running_dialog,
};

fn default_data_dir(exe_path: Option<&std::path::Path>, repo_root: Option<&std::path::Path>) -> PathBuf {
    if let Ok(env_dir) = std::env::var("SUSHI_DATA_DIR")
        && !env_dir.trim().is_empty()
    {
        return PathBuf::from(env_dir);
    }
    if let Some(root) = repo_root
        && root.join("pyproject.toml").is_file()
    {
        return root.join("data");
    }
    if let Some(exe) = exe_path
        && let Some(parent) = exe.parent()
        && parent.join("python").is_dir()
    {
        if let Ok(local_app) = std::env::var("LOCALAPPDATA") {
            return PathBuf::from(local_app).join("Sushi").join("data");
        }
    }
    PathBuf::from("data")
}

fn default_log_path(data_dir: &std::path::Path) -> PathBuf {
    data_dir.join("logs").join("launcher.log")
}

fn parse_u16_arg(args: &[String], flag: &str) -> Option<u16> {
    args.windows(2)
        .find(|w| w[0] == flag)
        .and_then(|w| w[1].parse::<u16>().ok())
}

fn parse_path_arg(args: &[String], flag: &str) -> Option<PathBuf> {
    args.windows(2)
        .find(|w| w[0] == flag)
        .map(|w| PathBuf::from(&w[1]))
}

fn main() -> ExitCode {
    let args: Vec<String> = std::env::args().collect();
    let port = parse_u16_arg(&args, "--port")
        .or_else(|| {
            std::env::var("SUSHI_PORT")
                .ok()
                .and_then(|v| v.parse::<u16>().ok())
        })
        .unwrap_or(DEFAULT_PORT);
    let repo_root = parse_path_arg(&args, "--repo-root");
    let exe_path = std::env::current_exe().ok();
    let data_dir = parse_path_arg(&args, "--data-dir")
        .unwrap_or_else(|| default_data_dir(exe_path.as_deref(), repo_root.as_deref()));
    let log_path = default_log_path(&data_dir);
    let health_timeout_ms = args
        .windows(2)
        .find(|w| w[0] == "--health-timeout-ms")
        .and_then(|w| w[1].parse::<u64>().ok())
        .unwrap_or(30_000);

    let _guard = match SingleInstanceGuard::acquire(SINGLE_INSTANCE_MUTEX_NAME) {
        Ok(Some(g)) => g,
        Ok(None) => {
            show_already_running_dialog(port);
            return ExitCode::SUCCESS;
        }
        Err(detail) => {
            present_failure_dialog(&StartupFailure::SpawnError { detail }, &log_path);
            return ExitCode::FAILURE;
        }
    };

    if matches!(check_health_once(port), Ok(true)) {
        show_already_running_dialog(port);
        return ExitCode::SUCCESS;
    }
    if is_port_occupied_by_other(port) {
        present_failure_dialog(&StartupFailure::PortInUse { port }, &log_path);
        return ExitCode::FAILURE;
    }

    let override_bin = std::env::var_os("SUSHI_BRAIN_BIN").map(PathBuf::from);
    let mut spec = match resolve_brain_launch_spec(
        exe_path.as_deref(),
        repo_root.as_deref(),
        port,
        override_bin.as_deref(),
    ) {
        Ok(s) => s,
        Err(fail) => {
            present_failure_dialog(&fail, &log_path);
            return ExitCode::FAILURE;
        }
    };

    let first_run_flag = args.iter().any(|a| a == "--first-run");
    let first_run_marker = data_dir.join(".first_run_done");
    let is_first_run =
        first_run_flag || (spec.isolated_python && !first_run_marker.is_file());
    if is_first_run {
        enable_first_run_byok(&mut spec);
    }

    if args.iter().any(|a| a == "--dry-run") {
        return ExitCode::SUCCESS;
    }

    if spec.isolated_python {
        seed_bundled_runtime_assets(&spec.working_dir, &data_dir);
    }

    let mut child = match LauncherChild::spawn(&spec, &log_path, &data_dir) {
        Ok(c) => c,
        Err(fail) => {
            present_failure_dialog(&fail, &log_path);
            return ExitCode::FAILURE;
        }
    };

    if let Err(fail) = child.wait_for_health(port, Duration::from_millis(health_timeout_ms)) {
        child.shutdown_cleanly(port, Duration::from_secs(3));
        present_failure_dialog(&fail, &log_path);
        return ExitCode::FAILURE;
    }

    if is_first_run {
        let _ = std::fs::create_dir_all(&data_dir);
        let _ = std::fs::write(&first_run_marker, b"1\n");
    }

    let _exit_code = child.wait_until_exit();
    child.shutdown_cleanly(port, Duration::from_secs(5));
    let _ = apply_staged_update_on_quit(&data_dir);
    ExitCode::SUCCESS
}
