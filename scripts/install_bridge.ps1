<#
.SYNOPSIS
    Installs (or removes) the Painter side of substance-painter-mcp on Windows.

.DESCRIPTION
    Writes a small loader into Painter's python\startup folder. The loader runs
    painter_plugin\painter_bridge.py from this repository, so after a `git pull`
    you only need to restart Painter. Symlinks are not used because they need
    Developer Mode or admin rights on Windows.

    Uses your real Documents folder, including when OneDrive redirects it.

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File scripts\install_bridge.ps1

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File scripts\install_bridge.ps1 -Uninstall
#>
param(
    [switch]$Uninstall,
    # Override if your Painter python folder lives elsewhere.
    [string]$StartupFolder
)

$ErrorActionPreference = "Stop"

$repo = Split-Path -Parent $PSScriptRoot
$source = Join-Path $repo "painter_plugin\painter_bridge.py"
if (-not $StartupFolder) {
    $documents = [Environment]::GetFolderPath("MyDocuments")
    $StartupFolder = Join-Path $documents "Adobe\Adobe Substance 3D Painter\python\startup"
}
$target = Join-Path $StartupFolder "painter_bridge.py"

if ($Uninstall) {
    if (Test-Path $target) {
        Remove-Item $target
        Write-Host "Removed $target. Restart Painter to stop the bridge."
    } else {
        Write-Host "Nothing to remove: $target doesn't exist."
    }
    exit 0
}

if (-not (Test-Path $source)) {
    throw "Can't find $source. Run this script from inside the repository."
}

New-Item -ItemType Directory -Force -Path $StartupFolder | Out-Null

# Forward slashes keep the path valid inside a Python string literal.
$sourceForPython = ($source -replace '\\', '/') -replace '"', '\"'
$loader = @"
# Installed by substance-painter-mcp scripts\install_bridge.ps1.
# Loads the bridge from the repository, so restarting Painter picks up changes.
import importlib.util as _util

_SOURCE = "$sourceForPython"
_spec = _util.spec_from_file_location("substance_painter_mcp_bridge", _SOURCE)
_bridge = _util.module_from_spec(_spec)
_spec.loader.exec_module(_bridge)

start_plugin = _bridge.start_plugin
close_plugin = _bridge.close_plugin
"@

# UTF-8 without a BOM.
[IO.File]::WriteAllText($target, $loader, (New-Object System.Text.UTF8Encoding($false)))

Write-Host "Installed $target"
Write-Host "It loads $source"
Write-Host ""
Write-Host "Restart Substance 3D Painter. Its log (Window > Log) should then show:"
Write-Host "  Bridge listening on 127.0.0.1:<port> (details in $env:LOCALAPPDATA\substance-painter-mcp\bridge.json)"
