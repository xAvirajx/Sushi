<#
.SYNOPSIS
Build the unsigned Windows native launcher and SushiSetup.exe installer.
#>
[CmdletBinding()]
param(
    [switch]$DryRun,
    [switch]$SkipCargo
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path
$ScriptPath = Join-Path $PSScriptRoot "build_installer.py"

$uvCmd = Get-Command uv -ErrorAction SilentlyContinue
$argsList = @($ScriptPath)
if ($DryRun) { $argsList += "--dry-run" }
if ($SkipCargo) { $argsList += "--skip-cargo" }

if ($uvCmd) {
    & $uvCmd.Source run python @argsList
} else {
    & python @argsList
}
if ($LASTEXITCODE -ne 0) {
    throw "build_installer.py failed with exit code $LASTEXITCODE"
}
