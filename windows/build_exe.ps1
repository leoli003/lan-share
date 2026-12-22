# Build the single-file Windows client (LanShare.exe) with PyInstaller.
# Usage:
#   powershell -ExecutionPolicy Bypass -File windows\build_exe.ps1
#   powershell -ExecutionPolicy Bypass -File windows\build_exe.ps1 -Version 1.2
param(
    [string]$Python = "python",
    [string]$OutDir = "dist",
    [string]$Version = ""
)

$ErrorActionPreference = "Stop"
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$repo = Split-Path -Parent $here
$verFile = Join-Path $here "_ver.py"

Push-Location $repo
$original = $null
try {
    if ($Version -ne "") {
        $original = Get-Content -Raw -LiteralPath $verFile
        Set-Content -LiteralPath $verFile -Value "VERSION = `"$Version`"" -Encoding UTF8
        Write-Host "Building version $Version"
    }
    & $Python -m pip install --quiet pyinstaller PySide6-Essentials
    $ico = Join-Path $here "lanshare.ico"
    & $Python -m PyInstaller --onefile --windowed --name LanShare `
        --icon $ico --add-data "$ico;." `
        --distpath $OutDir --workpath build --specpath . --noconfirm `
        (Join-Path $here "lanshare_win.py")
    Write-Host "Done -> $(Join-Path $repo (Join-Path $OutDir 'LanShare.exe'))"
} finally {
    if ($Version -ne "" -and $null -ne $original) {
        Set-Content -LiteralPath $verFile -Value $original -NoNewline -Encoding UTF8
    }
    Pop-Location
}
