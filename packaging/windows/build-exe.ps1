<#
.SYNOPSIS
Build the unsigned Windows native launcher, SushiSetup.exe installer, portable zip archive, and SHA256SUMS.txt.
#>
[CmdletBinding()]
param(
    [switch]$DryRun,
    [switch]$SkipCargo,
    [switch]$SkipPython,
    [switch]$BundleMediaTools
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path
$ScriptPath = Join-Path $PSScriptRoot "build_installer.py"

$uvCmd = Get-Command uv -ErrorAction SilentlyContinue
$argsList = @($ScriptPath)
if ($DryRun) { $argsList += "--dry-run" }
if ($SkipCargo) { $argsList += "--skip-cargo" }
if ($SkipPython) { $argsList += "--skip-python" }
if ($BundleMediaTools) { $argsList += "--bundle-media-tools" }

if ($uvCmd) {
    & $uvCmd.Source run python @argsList
} else {
    & python @argsList
}
if ($LASTEXITCODE -ne 0) {
    throw "build_installer.py failed with exit code $LASTEXITCODE"
}

if (-not $DryRun) {
    $distDir = Join-Path $RepoRoot "dist\windows"
    if (Test-Path $distDir) {
        Write-Host "`nRelease artifacts in $distDir :"
        Get-ChildItem -File $distDir | Select-Object Name, Length, LastWriteTime | Format-Table -AutoSize
    }
}
