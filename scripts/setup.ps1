# One-shot setup for Live Audio Transcriber on Windows 10/11.
#
#   1. installs uv if it is missing (winget, else the official per-user installer)
#   2. syncs the locked environment from uv.lock - uv fetches Python 3.11+ itself
#      when the PC has none
#   3. downloads and SHA-256-verifies the ONNX models (~490 MB)
#
# Run:  powershell -ExecutionPolicy Bypass -File scripts\setup.ps1
$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
Set-Location $Root

Write-Host "== Live Audio Transcriber setup (Windows) =="

function Find-Uv {
    $cmd = Get-Command uv -ErrorAction SilentlyContinue
    if ($cmd) { return $cmd.Source }
    $local = Join-Path $env:USERPROFILE ".local\bin\uv.exe"
    if (Test-Path $local) { return $local }
    return $null
}

$Uv = Find-Uv
if (-not $Uv) {
    Write-Host "-- uv not found; installing it (per-user, no admin rights needed) ..."
    if (Get-Command winget -ErrorAction SilentlyContinue) {
        try {
            winget install --id astral-sh.uv -e --accept-source-agreements --accept-package-agreements --disable-interactivity | Out-Null
        } catch { }
    }
    $Uv = Find-Uv
    if (-not $Uv) {
        Invoke-RestMethod -Uri "https://astral.sh/uv/install.ps1" | Invoke-Expression
        $env:Path = (Join-Path $env:USERPROFILE ".local\bin") + ";" + $env:Path
        $Uv = Find-Uv
    }
}
if (-not $Uv) {
    Write-Host "ERROR: could not install uv. Install it manually and re-run:"
    Write-Host "       https://docs.astral.sh/uv/getting-started/installation/"
    exit 1
}

Write-Host "-- $(& $Uv --version) - syncing the locked environment (Python 3.11+ is fetched by uv when missing) ..."
& $Uv sync --locked
if ($LASTEXITCODE -ne 0) { Write-Host "ERROR: uv sync failed"; exit 1 }

$PyBin = Join-Path $Root ".venv\Scripts\python.exe"
if (-not (Test-Path $PyBin)) { Write-Host "ERROR: .venv was not created"; exit 1 }

Write-Host "-- downloading / verifying ONNX models (about 490 MB on first run) ..."
& $PyBin scripts\download_models.py
if ($LASTEXITCODE -ne 0) { Write-Host "ERROR: model download failed"; exit 1 }

Write-Host ""
Write-Host "Setup complete."
Write-Host "  Start the app:   run.bat        (or: uv run live-transcriber)"
Write-Host "  Self test:       uv run scripts\selftest.py"
Write-Host "  Unit tests:      uv run pytest"
Write-Host ""
Write-Host "The overlay appears at the bottom of the screen and listens to the default playback device."
Write-Host "If the speech models are missing, the app offers to download them on first start."
Write-Host "Right-click the overlay (or use the tray icon) for Settings."
