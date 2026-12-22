<#
.SYNOPSIS
Registers or uninstalls the Project Sushi Session 1 Task Scheduler watchdog job.

.DESCRIPTION
Runs `uv run sushi watchdog` inside Windows Interactive Session 1
("Run only when user is logged on") so UIA, CDP, audio wake, and Wispr Flow
hotkeys work properly. Never installs a Session 0 Windows Service.
#>
[CmdletBinding()]
param(
    [string]$TaskName = "ProjectSushiSession1",
    [string]$RepoRoot = "D:\Sushi V2",
    [string]$LauncherExe = "",
    [switch]$InstallShortcut,
    [switch]$Uninstall,
    [switch]$DryRun
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$userId = "$env:USERDOMAIN\$env:USERNAME"
$quotedRoot = '"' + $RepoRoot.TrimEnd('\') + '"'

if ($Uninstall) {
    $cmdPreview = "Unregister-ScheduledTask -TaskName `"$TaskName`" -Confirm:`$false"
    if ($DryRun) {
        Write-Output "[DRY-RUN] $cmdPreview"
        exit 0
    }
    if (Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue) {
        Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
        Write-Output "[install_session1_task] Unregistered task '$TaskName'."
    } else {
        Write-Output "[install_session1_task] Task '$TaskName' not present."
    }
    exit 0
}

$uvCmd = Get-Command uv -ErrorAction SilentlyContinue
$uvExe = if ($uvCmd) { $uvCmd.Source } else { "uv" }
$useLauncher = ($LauncherExe -and (Test-Path $LauncherExe))

if ($DryRun) {
    Write-Output "[DRY-RUN] TaskName=$TaskName"
    Write-Output "[DRY-RUN] Principal=New-ScheduledTaskPrincipal -UserId `"$userId`" -LogonType Interactive -RunLevel Limited"
    Write-Output "[DRY-RUN] Trigger=New-ScheduledTaskTrigger -AtLogOn -User `"$userId`""
    if ($useLauncher) {
        Write-Output "[DRY-RUN] Action=New-ScheduledTaskAction -Execute `"$LauncherExe`" -WorkingDirectory `"$(Split-Path $LauncherExe -Parent)`""
    } else {
        Write-Output "[DRY-RUN] Action=New-ScheduledTaskAction -Execute `"$uvExe`" -Argument `"run sushi watchdog`" -WorkingDirectory $quotedRoot"
    }
    Write-Output "[DRY-RUN] Register-ScheduledTask -TaskName `"$TaskName`" -Force"
    if ($InstallShortcut) {
        Write-Output "[DRY-RUN] $uvExe run python scripts/install_desktop_shortcut.py --dry-run"
    }
    exit 0
}

if ($useLauncher) {
    $action = New-ScheduledTaskAction `
        -Execute $LauncherExe `
        -WorkingDirectory (Split-Path $LauncherExe -Parent)
} else {
    $action = New-ScheduledTaskAction `
        -Execute $uvExe `
        -Argument "run sushi watchdog" `
        -WorkingDirectory $RepoRoot
}

$trigger = New-ScheduledTaskTrigger -AtLogOn -User $userId

$principal = New-ScheduledTaskPrincipal `
    -UserId $userId `
    -LogonType Interactive `
    -RunLevel Limited

$settings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit (New-TimeSpan -Days 365) `
    -RestartCount 3 `
    -RestartInterval (New-TimeSpan -Minutes 1)

Register-ScheduledTask `
    -TaskName $TaskName `
    -Action $action `
    -Trigger $trigger `
    -Principal $principal `
    -Settings $settings `
    -Description "Project Sushi Interactive Session 1 Watchdog (<=1024 MiB soft / 1536 MiB hard)" `
    -Force | Out-Null

Write-Output "[install_session1_task] Registered Interactive Session 1 task '$TaskName' for $userId."

if ($InstallShortcut) {
    $shortcutScript = Join-Path $RepoRoot "scripts\install_desktop_shortcut.py"
    if (Test-Path $shortcutScript) {
        & $uvExe run python $shortcutScript
        Write-Output "[install_session1_task] Installed Launch Sushi Desktop & Start Menu shortcuts."
    }
}
