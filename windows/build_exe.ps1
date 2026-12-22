# Build the single-file Windows client (LanShare.exe) with PyInstaller.
# Usage (from anywhere):  powershell -ExecutionPolicy Bypass -File windows\build_exe.ps1
param(
    [string]$Python = "python",
    [string]$OutDir = "dist"
)

$ErrorActionPreference = "Stop"
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$repo = Split-Path -Parent $here

Push-Location $repo
try {
    & $Python -m pip install --quiet pyinstaller
    & $Python -m PyInstaller --onefile --windowed --name LanShare `
        --distpath $OutDir --workpath build --specpath . --noconfirm `
        (Join-Path $here "lanshare_win.py")
    Write-Host "Done -> $(Join-Path $repo (Join-Path $OutDir 'LanShare.exe'))"
} finally {
    Pop-Location
}
