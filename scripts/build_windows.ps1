# Build the Windows bundle: dist\LiveTranscriber\LiveTranscriber.exe
#   powershell -ExecutionPolicy Bypass -File scripts\build_windows.ps1
# Requires the project environment (run scripts\setup.ps1 first); PyInstaller is
# part of the uv dev dependency group and is synced automatically.
$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
Set-Location $Root
$Py = Join-Path $Root ".venv\Scripts\python.exe"

if (Get-Command uv -ErrorAction SilentlyContinue) {
    uv sync --locked
    if ($LASTEXITCODE -ne 0) { Write-Error "uv sync failed"; exit 1 }
} elseif (-not (Test-Path $Py)) {
    Write-Error "Run scripts\setup.ps1 first (no .venv and no uv found)"
    exit 1
}
if (-not (Test-Path $Py)) { Write-Error "No .venv found after sync"; exit 1 }
& $Py -c "import PyInstaller" 2>$null
if ($LASTEXITCODE -ne 0) { & $Py -m pip install --upgrade pyinstaller | Out-Null }

Write-Host "-- building bundle with PyInstaller ..."
& $Py -m PyInstaller --noconfirm --clean live_transcriber.spec
if ($LASTEXITCODE -ne 0) { Write-Error "PyInstaller build failed"; exit 1 }

$Out = Join-Path $Root "dist\LiveTranscriber"
# Ship the models inside the bundle when they have been downloaded already
if (Test-Path (Join-Path $Root "models\sherpa-onnx-nemo-parakeet-tdt-0.6b-v3-int8")) {
    Write-Host "-- copying models into the bundle ..."
    if (Test-Path (Join-Path $Out "models")) { Remove-Item -Recurse -Force (Join-Path $Out "models") }
    Copy-Item -Recurse -Force (Join-Path $Root "models") (Join-Path $Out "models")
}
Copy-Item -Force (Join-Path $Root "README.md") $Out -ErrorAction SilentlyContinue
Copy-Item -Force (Join-Path $Root "LICENSE") $Out -ErrorAction SilentlyContinue
Copy-Item -Force (Join-Path $Root "THIRD_PARTY_NOTICES.md") $Out -ErrorAction SilentlyContinue

Write-Host ""
Write-Host "Done: $Out\LiveTranscriber.exe"
Write-Host "If the bundle has no models folder, the app offers to download them on first start"
Write-Host "(or run once from a terminal:  LiveTranscriber.exe --download-models)"
