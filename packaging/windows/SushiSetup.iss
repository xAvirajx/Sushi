; Project Sushi — Unsigned Windows Installer (Inno Setup 6)
; Produces single-file dist\windows\SushiSetup.exe (per-user install, no admin required).

#define MyAppName "Sushi"
#define MyAppVersion "1.0.0"
#define MyAppPublisher "Project Sushi"
#define MyAppURL "http://127.0.0.1:8090/"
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
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
UninstallDisplayIcon={app}\{#MyAppExeName}
; Unsigned build for v1 (no Authenticode certificate required)
SignedUninstaller=no

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked
Name: "startatlogin"; Description: "Start Sushi automatically at Windows login"; GroupDescription: "Startup:"; Flags: unchecked

[Files]
Source: "..\..\dist\windows\stage\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; IconFilename: "{app}\sushi.ico"; WorkingDir: "{app}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; IconFilename: "{app}\sushi.ico"; WorkingDir: "{app}"; Tasks: desktopicon

[Run]
; Only register Session 1 Task Scheduler entry when user explicitly checked "Start at login"
Filename: "powershell.exe"; Parameters: "-NoProfile -NonInteractive -ExecutionPolicy Bypass -File ""{app}\scripts\install_session1_task.ps1"" -LauncherExe ""{app}\{#MyAppExeName}"""; Flags: runhidden; Tasks: startatlogin
Filename: "{app}\{#MyAppExeName}"; Description: "{cm:LaunchProgram,{#StringChange(MyAppName, '&', '&&')}}"; Flags: nowait postinstall skipifsilent

[UninstallRun]
Filename: "powershell.exe"; Parameters: "-NoProfile -NonInteractive -ExecutionPolicy Bypass -File ""{app}\scripts\install_session1_task.ps1"" -Uninstall"; Flags: runhidden; RunOnceId: "UnregisterSushiSession1Task"
