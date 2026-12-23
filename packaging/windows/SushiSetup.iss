; Project Sushi — Unsigned Windows Installer (Inno Setup 6)
; Produces single-file dist\windows\SushiSetup.exe (per-user install, no admin required).

#define MyAppName "Sushi"
#ifndef MyAppVersion
  #define MyAppVersion "2.0.0"
#endif
#define MyAppPublisher "Project Sushi"
#define MyAppURL "https://github.com/xAvirajx/Sushi"
#define MyAppExeName "sushi_launcher.exe"

[Setup]
AppId={{7E8E1E3F-1B74-4F55-9614-12F56F9F2026}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher={#MyAppPublisher}
AppPublisherURL={#MyAppURL}
DefaultDirName={localappdata}\Programs\Sushi
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
OutputDir=..\..\dist\windows
OutputBaseFilename=SushiSetup
SetupIconFile=..\..\src\sushi\server\static\sushi.ico
Compression=lzma2/ultra64
SolidCompression=yes
WizardStyle=modern
UninstallDisplayName={#MyAppName}
UninstallDisplayIcon={app}\sushi.ico
; Unsigned per-user build (no Authenticode certificate required)
SignedUninstaller=no

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked
Name: "startatlogin"; Description: "Start Sushi with Windows (Interactive Session 1)"; GroupDescription: "Startup:"; Flags: unchecked

[Files]
; Defense-in-depth exclusions ensure local secrets, DBs, logs, and sandboxes are never packed.
; Note: USER.md.template, config\, models\, python\, src\sushi_native\, and optional bin\ are included cleanly.
Source: "..\..\dist\windows\stage\*"; DestDir: "{app}"; Excludes: ".env,.env.*,.honeytoken.env,*.db,*.db-shm,*.db-wal,*.sqlite,*.sqlite3,*.log,*.pdb,*.pem,*.key,*.pfx,*.p12,USER.md,honeytokens.json,logs\*,.audit-sandbox\*,__pycache__\*"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; IconFilename: "{app}\sushi.ico"; WorkingDir: "{app}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; IconFilename: "{app}\sushi.ico"; WorkingDir: "{app}"; Tasks: desktopicon

[Run]
; Only register Session 1 Task Scheduler entry when user explicitly checked "Start Sushi with Windows"
Filename: "powershell.exe"; Parameters: "-NoProfile -NonInteractive -ExecutionPolicy Bypass -File ""{app}\scripts\install_session1_task.ps1"" -LauncherExe ""{app}\{#MyAppExeName}"""; Flags: runhidden; Tasks: startatlogin
; First launch after install starts Sushi, spawns the top-center floating orb, and opens the BYOK Setup Modal.
Filename: "{app}\{#MyAppExeName}"; Parameters: "--first-run"; Description: "{cm:LaunchProgram,{#StringChange(MyAppName, '&', '&&')}} (opens BYOK setup)"; Flags: nowait postinstall skipifsilent

[UninstallRun]
Filename: "powershell.exe"; Parameters: "-NoProfile -NonInteractive -ExecutionPolicy Bypass -File ""{app}\scripts\install_session1_task.ps1"" -Uninstall"; Flags: runhidden; RunOnceId: "UnregisterSushiSession1Task"
