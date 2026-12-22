#![cfg_attr(not(test), windows_subsystem = "windows")]

use std::fs;
use std::path::{Path, PathBuf};
use std::process::{Command, ExitCode};

#[cfg(windows)]
mod ui {
    use std::ffi::OsStr;
    use std::os::windows::ffi::OsStrExt;
    use windows::Win32::UI::WindowsAndMessaging::{
        IDYES, MB_DEFBUTTON2, MB_ICONERROR, MB_ICONINFORMATION, MB_ICONQUESTION, MB_OK,
        MB_SETFOREGROUND, MB_YESNO, MessageBoxW,
    };
    use windows::core::PCWSTR;

    fn wide(s: &str) -> Vec<u16> {
        OsStr::new(s).encode_wide().chain(Some(0)).collect()
    }

    pub fn ask_yes_no(title: &str, body: &str, default_yes: bool) -> bool {
        let t = wide(title);
        let b = wide(body);
        let mut flags = MB_YESNO | MB_ICONQUESTION | MB_SETFOREGROUND;
        if !default_yes {
            flags |= MB_DEFBUTTON2;
        }
        unsafe { MessageBoxW(None, PCWSTR(b.as_ptr()), PCWSTR(t.as_ptr()), flags) == IDYES }
    }

    pub fn info(title: &str, body: &str) {
        let t = wide(title);
        let b = wide(body);
        unsafe {
            let _ = MessageBoxW(
                None,
                PCWSTR(b.as_ptr()),
                PCWSTR(t.as_ptr()),
                MB_OK | MB_ICONINFORMATION | MB_SETFOREGROUND,
            );
        }
    }

    pub fn error(title: &str, body: &str) {
        let t = wide(title);
        let b = wide(body);
        unsafe {
            let _ = MessageBoxW(
                None,
                PCWSTR(b.as_ptr()),
                PCWSTR(t.as_ptr()),
                MB_OK | MB_ICONERROR | MB_SETFOREGROUND,
            );
        }
    }
}

#[cfg(not(windows))]
mod ui {
    pub fn ask_yes_no(_title: &str, _body: &str, _default_yes: bool) -> bool {
        true
    }
    pub fn info(_title: &str, _body: &str) {}
    pub fn error(_title: &str, _body: &str) {}
}

fn default_install_dir() -> PathBuf {
    if let Ok(local_app) = std::env::var("LOCALAPPDATA")
        && !local_app.trim().is_empty()
    {
        return PathBuf::from(local_app).join("Programs").join("Sushi");
    }
    PathBuf::from("SushiInstall")
}

fn copy_dir_recursive(src: &Path, dst: &Path) -> std::io::Result<()> {
    fs::create_dir_all(dst)?;
    for entry in fs::read_dir(src)? {
        let entry = entry?;
        let target = dst.join(entry.file_name());
        if entry.file_type()?.is_dir() {
            copy_dir_recursive(&entry.path(), &target)?;
        } else {
            fs::copy(entry.path(), target)?;
        }
    }
    Ok(())
}

fn create_start_menu_shortcut(install_dir: &Path) {
    let launcher = install_dir.join("sushi_launcher.exe");
    let ico = install_dir.join("sushi.ico");
    let Ok(appdata) = std::env::var("APPDATA") else {
        return;
    };
    let lnk = PathBuf::from(appdata)
        .join("Microsoft")
        .join("Windows")
        .join("Start Menu")
        .join("Programs")
        .join("Sushi.lnk");
    let q = |p: &Path| format!("'{}'", p.display().to_string().replace('\'', "''"));
    let script = format!(
        "$ws = New-Object -ComObject WScript.Shell; \
         $sc = $ws.CreateShortcut({}); \
         $sc.TargetPath = {}; \
         $sc.WorkingDirectory = {}; \
         $sc.IconLocation = {}; \
         $sc.Description = 'Project Sushi'; \
         $sc.Save()",
        q(&lnk),
        q(&launcher),
        q(install_dir),
        q(&ico),
    );
    let _ = Command::new("powershell.exe")
        .args(["-NoProfile", "-NonInteractive", "-Command", &script])
        .status();
}

fn main() -> ExitCode {
    let args: Vec<String> = std::env::args().collect();
    let silent = args
        .iter()
        .any(|a| a.eq_ignore_ascii_case("/SILENT") || a.eq_ignore_ascii_case("--silent"));
    let uninstall = args
        .iter()
        .any(|a| a.eq_ignore_ascii_case("--uninstall") || a.eq_ignore_ascii_case("/UNINSTALL"));
    let explicit_autostart = args.iter().any(|a| a == "--start-at-login");
    let dry_run = args.iter().any(|a| a == "--dry-run");

    let dest_dir = args
        .windows(2)
        .find(|w| w[0] == "--dest")
        .map(|w| PathBuf::from(&w[1]))
        .unwrap_or_else(default_install_dir);

    if uninstall {
        if !dry_run {
            let task_ps1 = dest_dir.join("scripts").join("install_session1_task.ps1");
            if task_ps1.is_file() {
                let _ = Command::new("powershell.exe")
                    .args([
                        "-NoProfile",
                        "-NonInteractive",
                        "-ExecutionPolicy",
                        "Bypass",
                        "-File",
                        &task_ps1.display().to_string(),
                        "-Uninstall",
                    ])
                    .status();
            }
            let _ = fs::remove_dir_all(&dest_dir);
        }
        return ExitCode::SUCCESS;
    }

    let exe_dir = std::env::current_exe()
        .ok()
        .and_then(|p| p.parent().map(PathBuf::from))
        .unwrap_or_else(|| PathBuf::from("."));
    let source_stage = args
        .windows(2)
        .find(|w| w[0] == "--source")
        .map(|w| PathBuf::from(&w[1]))
        .unwrap_or_else(|| {
            let sibling = exe_dir.join("stage");
            if sibling.is_dir() {
                sibling
            } else {
                exe_dir
            }
        });

    if !silent
        && !ui::ask_yes_no(
            "Install Project Sushi",
            &format!(
                "Install Sushi to:\n{}\n\nThis installs locally for your user without administrator rights.",
                dest_dir.display()
            ),
            true,
        )
    {
        return ExitCode::SUCCESS;
    }

    if dry_run {
        return ExitCode::SUCCESS;
    }

    if let Err(err) = copy_dir_recursive(&source_stage, &dest_dir) {
        if !silent {
            ui::error("Sushi Installer Error", &format!("Install failed: {err}"));
        }
        return ExitCode::FAILURE;
    }

    create_start_menu_shortcut(&dest_dir);

    // Never register Start-at-login silently: only when explicit flag or user clicks Yes
    let enable_autostart = explicit_autostart
        || (!silent
            && ui::ask_yes_no(
                "Start at login (Optional)",
                "Would you like Sushi to start automatically when you sign in to Windows?",
                false,
            ));

    if enable_autostart {
        let task_ps1 = dest_dir.join("scripts").join("install_session1_task.ps1");
        let launcher_exe = dest_dir.join("sushi_launcher.exe");
        if task_ps1.is_file() {
            let _ = Command::new("powershell.exe")
                .args([
                    "-NoProfile",
                    "-NonInteractive",
                    "-ExecutionPolicy",
                    "Bypass",
                    "-File",
                    &task_ps1.display().to_string(),
                    "-LauncherExe",
                    &launcher_exe.display().to_string(),
                ])
                .status();
        }
    }

    if !silent {
        ui::info(
            "Sushi Installed",
            &format!(
                "Sushi has been installed to:\n{}\n\nLaunch Sushi from your Start Menu anytime.",
                dest_dir.display()
            ),
        );
    }
    ExitCode::SUCCESS
}
