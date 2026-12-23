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

const UNINSTALL_REG_KEY: &str =
    r"HKCU\Software\Microsoft\Windows\CurrentVersion\Uninstall\ProjectSushi";
const APP_VERSION: &str = env!("CARGO_PKG_VERSION");

fn default_install_dir() -> PathBuf {
    if let Ok(local_app) = std::env::var("LOCALAPPDATA")
        && !local_app.trim().is_empty()
    {
        return PathBuf::from(local_app).join("Programs").join("Sushi");
    }
    PathBuf::from("SushiInstall")
}

fn default_data_dir() -> PathBuf {
    if let Ok(local_app) = std::env::var("LOCALAPPDATA")
        && !local_app.trim().is_empty()
    {
        return PathBuf::from(local_app).join("Sushi").join("data");
    }
    PathBuf::from("data")
}

fn copy_dir_recursive(src: &Path, dst: &Path) -> std::io::Result<()> {
    fs::create_dir_all(dst)?;
    for entry in fs::read_dir(src)? {
        let entry = entry?;
        let src_path = entry.path();
        let target = dst.join(entry.file_name());
        if entry.file_type()?.is_dir() {
            copy_dir_recursive(&src_path, &target)?;
        } else if src_path != target {
            fs::copy(src_path, target)?;
        }
    }
    Ok(())
}

fn seed_models_if_missing(install_dir: &Path, data_dir: &Path) {
    let bundled = install_dir.join("models");
    if !bundled.is_dir() {
        return;
    }
    let dest = data_dir.join("models");
    let _ = fs::create_dir_all(&dest);
    if let Ok(entries) = fs::read_dir(bundled) {
        for entry in entries.flatten() {
            let src = entry.path();
            if src.is_file() {
                let target = dest.join(entry.file_name());
                if !target.exists() {
                    let _ = fs::copy(src, target);
                }
            }
        }
    }
}

fn run_hidden(mut cmd: Command) {
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        const CREATE_NO_WINDOW: u32 = 0x0800_0000;
        cmd.creation_flags(CREATE_NO_WINDOW);
    }
    let _ = cmd.status();
}

fn create_shortcut(lnk_path: &Path, install_dir: &Path) {
    let launcher = install_dir.join("sushi_launcher.exe");
    let ico = install_dir.join("sushi.ico");
    let q = |p: &Path| format!("'{}'", p.display().to_string().replace('\'', "''"));
    let script = format!(
        "$ws = New-Object -ComObject WScript.Shell; \
         $sc = $ws.CreateShortcut({}); \
         $sc.TargetPath = {}; \
         $sc.WorkingDirectory = {}; \
         $sc.IconLocation = {}; \
         $sc.Description = 'Project Sushi'; \
         $sc.Save()",
        q(lnk_path),
        q(&launcher),
        q(install_dir),
        q(&ico),
    );
    let mut cmd = Command::new("powershell.exe");
    cmd.args(["-NoProfile", "-NonInteractive", "-Command", &script]);
    run_hidden(cmd);
}

fn start_menu_shortcut_path() -> Option<PathBuf> {
    let appdata = std::env::var("APPDATA").ok()?;
    Some(
        PathBuf::from(appdata)
            .join("Microsoft")
            .join("Windows")
            .join("Start Menu")
            .join("Programs")
            .join("Sushi.lnk"),
    )
}

fn desktop_shortcut_path() -> Option<PathBuf> {
    let user_profile = std::env::var("USERPROFILE").ok()?;
    Some(PathBuf::from(user_profile).join("Desktop").join("Sushi.lnk"))
}

fn reg_add_value(name: &str, reg_type: &str, data: &str) {
    let mut cmd = Command::new("reg.exe");
    cmd.args([
        "add",
        UNINSTALL_REG_KEY,
        "/v",
        name,
        "/t",
        reg_type,
        "/d",
        data,
        "/f",
    ]);
    run_hidden(cmd);
}

fn register_uninstaller(install_dir: &Path, uninstaller_exe: &Path) {
    let icon = install_dir.join("sushi.ico");
    let uninstall_cmd = format!(
        "\"{}\" --uninstall --dest \"{}\"",
        uninstaller_exe.display(),
        install_dir.display()
    );
    reg_add_value("DisplayName", "REG_SZ", "Sushi");
    reg_add_value("DisplayVersion", "REG_SZ", APP_VERSION);
    reg_add_value("Publisher", "REG_SZ", "Project Sushi");
    reg_add_value("InstallLocation", "REG_SZ", &install_dir.display().to_string());
    reg_add_value("DisplayIcon", "REG_SZ", &icon.display().to_string());
    reg_add_value("UninstallString", "REG_SZ", &uninstall_cmd);
    reg_add_value("NoModify", "REG_DWORD", "1");
    reg_add_value("NoRepair", "REG_DWORD", "1");
}

fn remove_uninstaller_registry() {
    let mut cmd = Command::new("reg.exe");
    cmd.args(["delete", UNINSTALL_REG_KEY, "/f"]);
    run_hidden(cmd);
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
    let explicit_desktop = args.iter().any(|a| a == "--desktop-icon");
    let no_launch = args.iter().any(|a| a == "--no-launch");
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
                let mut cmd = Command::new("powershell.exe");
                cmd.args([
                    "-NoProfile",
                    "-NonInteractive",
                    "-ExecutionPolicy",
                    "Bypass",
                    "-File",
                    &task_ps1.display().to_string(),
                    "-Uninstall",
                ]);
                run_hidden(cmd);
            }
            if let Some(lnk) = start_menu_shortcut_path() {
                let _ = fs::remove_file(lnk);
            }
            if let Some(lnk) = desktop_shortcut_path() {
                let _ = fs::remove_file(lnk);
            }
            remove_uninstaller_registry();
            let _ = fs::remove_dir_all(&dest_dir);
        }
        return ExitCode::SUCCESS;
    }

    let current_exe = std::env::current_exe().ok();
    let exe_dir = current_exe
        .as_ref()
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
                exe_dir.clone()
            }
        });

    if !source_stage.join("sushi_launcher.exe").is_file() {
        if !silent {
            ui::error(
                "Sushi Installer Error",
                "Could not locate the bundled 'stage' folder next to SushiSetup.exe.\n\n\
                 If you downloaded the portable ZIP archive, extract the entire ZIP first and run SushiSetup.exe from the extracted folder.",
            );
        }
        return ExitCode::FAILURE;
    }

    if !silent
        && !ui::ask_yes_no(
            "Install Project Sushi",
            &format!(
                "Install Sushi v{APP_VERSION} to:\n{}\n\nThis installs locally for your user without administrator rights.",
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

    // Copy self as local uninstaller so Add or Remove Programs works standalone
    let local_uninstaller = dest_dir.join("sushi_setup.exe");
    if let Some(ref self_exe) = current_exe
        && self_exe != &local_uninstaller
    {
        let _ = fs::copy(self_exe, &local_uninstaller);
    }

    seed_models_if_missing(&dest_dir, &default_data_dir());

    if let Some(lnk) = start_menu_shortcut_path() {
        create_shortcut(&lnk, &dest_dir);
    }

    let add_desktop = explicit_desktop
        || (!silent
            && ui::ask_yes_no(
                "Desktop Shortcut (Optional)",
                "Would you like a Sushi shortcut on your Desktop?",
                false,
            ));
    if add_desktop && let Some(lnk) = desktop_shortcut_path() {
        create_shortcut(&lnk, &dest_dir);
    }

    // Never register Start-at-login silently: only when explicit flag or user clicks Yes
    let enable_autostart = explicit_autostart
        || (!silent
            && ui::ask_yes_no(
                "Start Sushi with Windows (Optional)",
                "Would you like Sushi to start automatically when you sign in to Windows?",
                false,
            ));

    if enable_autostart {
        let task_ps1 = dest_dir.join("scripts").join("install_session1_task.ps1");
        let launcher_exe = dest_dir.join("sushi_launcher.exe");
        if task_ps1.is_file() {
            let mut cmd = Command::new("powershell.exe");
            cmd.args([
                "-NoProfile",
                "-NonInteractive",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
                &task_ps1.display().to_string(),
                "-LauncherExe",
                &launcher_exe.display().to_string(),
            ]);
            run_hidden(cmd);
        }
    }

    if local_uninstaller.is_file() {
        register_uninstaller(&dest_dir, &local_uninstaller);
    }

    // First launch after install: spawn Sushi, floating orb, and BYOK Setup Modal
    let launcher_exe = dest_dir.join("sushi_launcher.exe");
    if !silent && !no_launch && launcher_exe.is_file() {
        let mut launch = Command::new(&launcher_exe);
        launch.arg("--first-run").current_dir(&dest_dir);
        #[cfg(windows)]
        {
            use std::os::windows::process::CommandExt;
            const CREATE_NO_WINDOW: u32 = 0x0800_0000;
            launch.creation_flags(CREATE_NO_WINDOW);
        }
        let _ = launch.spawn();
        ui::info(
            "Sushi Installed",
            &format!(
                "Sushi has been installed to:\n{}\n\nLaunching Sushi now — paste your free Gemini API key in the setup window to start talking!",
                dest_dir.display()
            ),
        );
    }
    ExitCode::SUCCESS
}
